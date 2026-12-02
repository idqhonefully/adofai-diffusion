# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""mus_ort_cli.py - MuScriptor 转谱的 ONNX 推理外包给 C# AdofaiOrt（常驻子进程）。

为什么要"常驻"（与 ort_cli_shim.py 的关键差别）:
    ort_cli_shim 服务的是 OSN1 的**单次前向** —— 一次调用起一个进程、传 bin、拿结果、退出，
    每首歌只发生几次，spawn 开销可忽略。
    MuScriptor 是**自回归解码**：KV cache 形状 [2, L, 1, 2600, H, Dh] fp32
    （small 447MB / medium 511MB / large 1.53GB），每步 decode 都要它。
    若沿用"一次一进程"，每步就得把这 447MB 搬进搬出 => 一首歌几千步 = 几百 GB IO。
    => 这里起**一个** `AdofaiOrt muscriptor-serve` 进程，cache 全程留在 C# 侧，
      一个 5 秒 chunk 的自回归循环整块跑完，只把 cond 递进去、把 token 序列拿回来。

协议：stdin 每行一条命令，字段用 TAB 分隔（安装路径可能含空格，空格分隔会被拆错）。
    启动后服务端先打印 READY 行（size/card/condLen/dim/melBins/cache）。
    cond <mel.bin> <T> <inst> <ds> <out_proj> <out_inst> <out_ds>
    gen  <cond.bin> <prompt_csv|-> <eos> <maxnew> <out_tokens.bin>
    ping / bye

启用开关：ADOFAI_MUS_ORT_CLI=1（便携包默认开；开发 venv 不设，走原 onnxruntime 路径）。
"""

import os
import re
import shutil
import subprocess
import threading
from collections import deque

import numpy as np

from ort_cli_shim import HERE, ORT_CLI_CUDA, ORT_DLL, resolve_ort_dll

MUS_ORT_CLI = os.environ.get("ADOFAI_MUS_ORT_CLI", "0").strip() in ("1", "true", "True")

# 转谱是否上显卡：None = 自动（按 size 与**实时空闲显存**决定）；True/False = 强制。
# 🔴 历史：2026-10-20 曾实测「CUDA 反而更慢」——KV cache（small 213MB / medium 487MB）
#    自回归每步都要用，cache 留在主机时每步要 H2D+D2H 各一整块 ⇒ 10 秒音频 2m39s 未完成
#    （同段 CPU 约 30s），所以那时只能默认关。
# 🔴 2026-11-27 修好：C# 侧改用 OrtIoBinding 把 cache 输入/输出绑到显存里的两块常驻 buffer
#    （A/B 双缓冲，每步只交换指针），每步跨总线的只剩 token[1]+pos[1] 与 logits[1395]。
#    本机实测 medium：384.7 → 35.5 ms/步（11×）、端到端 46s → 8s（5.8×），token 逐位相同。
#    ⇒ 现在 small/medium 默认上卡；large 仍禁止（权重 5.09G + cache 1.53G×2 超过 8G 卡，
#      实测 8.6s/步，比处理器还慢一倍）。
_MUS_CUDA_ENV = os.environ.get("ADOFAI_MUS_ORT_CUDA")
MUS_ORT_CUDA = (None if _MUS_CUDA_ENV is None or not _MUS_CUDA_ENV.strip()
                else _MUS_CUDA_ENV.strip() in ("1", "true", "True"))

# 转谱上卡的显存需求（MB）：权重 + 两块 cache + 工作区，本机实测 medium 峰值约 2.4G。
MUS_CUDA_NEED_MB = {"small": 1500, "medium": 2800}
# large 永远走处理器：权重 5.09G + cache 1.46G×2 ≈ 8G，8GB 卡会被挤进共享内存（越跑越慢）。
MUS_CUDA_FORBIDDEN = ("large",)
# 🔴 按栈禁：cuda118 档（ORT 1.16.3，给 10 系/Pascal）上了卡也没有收益。
#    2026-11-27 本机实测（RTX 4070）：同一模型同一份 cache 常驻显存的做法，
#      cuda13（ORT 1.30）= 30ms/步，cuda118（ORT 1.16.3）= 217ms/步，
#      而 1.16.3 走处理器就是 228ms/步 —— 显卡利用率 72~76%、显存占 6.6G，
#      是真的在算，只是 1.16 的 CUDA kernel 效率就差这一代。
#    收益≈0 而代价是白占 1GB 显存 + 建会话多 1 秒 ⇒ 干脆让这一档老实走处理器。
MUS_CUDA_SLOW_ARCH = ("cuda118",)


def _auto_cuda(size):
    """自动判据：small/medium + 有 N 卡 + 这套栈在卡上真能跑快 + 此刻空闲显存够 ⇒ 上卡。

    读不到空闲量时保守放行（引擎侧还会再兜一层：显存 buffer 备不好就整段回 CPU）。
    """
    if size in MUS_CUDA_FORBIDDEN or size not in MUS_CUDA_NEED_MB:
        return False
    if not ORT_CLI_CUDA:          # 引擎不是 CUDA 版，传 --cuda 只会白等
        return False
    try:
        from ort_cli_shim import _gpu_info, vram_free_mb, _installed_arch
        if _installed_arch() in MUS_CUDA_SLOW_ARCH:
            return False
        if not _gpu_info()[0]:
            return False
        free = vram_free_mb()
    except Exception:
        return False
    if free <= 0:
        return True
    return free >= MUS_CUDA_NEED_MB[size]

# 🔴 临时 bin 落包内 D 盘目录，绝不碰 C 盘（%TEMP% 在 C 盘）。
_TMP_ROOT = os.path.join(HERE, "onnx_poc", "_mus_tmp")

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _clean(s):
    return _ANSI.sub("", s or "").replace("\x00", "")


class MuscriptorCli:
    """`AdofaiOrt muscriptor-serve` 的客户端：一个实例 = 一个常驻进程 = 一次转谱任务。"""

    def __init__(self, model_dir, size, use_cuda=None):
        # 显式传参优先；否则看环境变量；再否则按 size + 实时空闲显存自动决定。
        if use_cuda is None:
            use_cuda = MUS_ORT_CUDA if MUS_ORT_CUDA is not None else _auto_cuda(size)
        else:
            use_cuda = bool(use_cuda)
        # 🔴 实时解析（不是 import 期常量）：用户可能在程序运行中才点「下载运行时」。
        exe = resolve_ort_dll()
        if not os.path.isfile(exe):
            raise RuntimeError(
                "转谱引擎缺失：找不到 AdofaiOrt.exe\n"
                "  期望位置：%s\n"
                "  请先回「环境检测」页点「下载运行时」"
                "（页面会按你的显卡自动选 CUDA 11.8 或 13），下完再重新开始。" % exe)

        os.makedirs(_TMP_ROOT, exist_ok=True)
        self._tmp = os.path.join(_TMP_ROOT, "run_%d" % os.getpid())
        shutil.rmtree(self._tmp, ignore_errors=True)
        os.makedirs(self._tmp, exist_ok=True)

        cmd = [exe, "muscriptor-serve", model_dir, size]
        if use_cuda:
            cmd.append("--cuda")
        # 🔴 CUDA 依赖搜索路径：ORT 加载 runtimes/win-x64/native/onnxruntime_providers_cuda.dll
        #    时，它依赖的 cublasLt64_13/cudnn64_9 等落在**exe 根目录**（DeployCudaNative 产物），
        #    不在该子目录里。不把 exe 目录塞进 PATH 就是 Error 126「找不到指定的模块」——
        #    2026-10-20 实测：不加必崩，加了 CUDA EP 正常注册。
        env = dict(os.environ)
        if use_cuda:
            env["PATH"] = os.path.dirname(os.path.abspath(exe)) + os.pathsep + env.get("PATH", "")
        # CREATE_NO_WINDOW：后端进程不该闪控制台窗
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=flags, env=env)

        # 🔴 必须有人读 stderr，否则 CUDA 路径会**死锁**（2026-11-27 实测）：
        #    ORT 的 CUDA EP 在装图时会针对每个 ScatterND 节点往 stderr 打一条 WARNING
        #    （medium 档实测 96 行 / 25152 字节），而 Windows 匿名管道默认只有 4KB，
        #    没人读 ⇒ 引擎卡在 write 上、GPU 占用 0%、Python 卡在 readline 等 READY ⇒ 双向互等。
        #    纯 CPU 路径没有这些警告，所以历史上只有 CUDA 会"神秘卡住"。
        #    => 起一条守护线程持续排空，只保留最近 200 行供失败时拼错误信息。
        self._err_tail = deque(maxlen=200)
        self._err_thread = threading.Thread(
            target=self._drain_stderr, name="mus-err", daemon=True)
        self._err_thread.start()

        info = self._wait_ready()
        self.info = info
        self.cuda = use_cuda
        self.card = self._num("card")
        self.cond_len = self._num("condLen")
        self.dim = self._num("dim")
        self.mel_bins = self._num("melBins")

    # ------------------------------------------------------------ 握手
    def _num(self, key, default=0):
        m = re.search(key + r"=(\d+)", self.info)
        return int(m.group(1)) if m else default

    def _drain_stderr(self):
        """持续排空引擎 stderr（防管道写满死锁），只留最近 200 行当"死因"。"""
        try:
            for line in self.proc.stderr:
                line = _clean(line).rstrip()
                if line:
                    self._err_tail.append(line)
        except Exception:
            pass

    def _err_text(self, limit=1500):
        """取 stderr 尾部若干字符（进程已退出时稍等排空线程收尾）。"""
        try:
            if self.proc.poll() is not None:
                self._err_thread.join(timeout=1.5)
        except Exception:
            pass
        txt = "\n".join(self._err_tail)
        return txt[-limit:]

    def _wait_ready(self):
        for _ in range(60):
            line = self.proc.stdout.readline()
            if not line:
                err = self._err_text(1200)
                # 模型没下完是最常见的另一类"看起来像崩了"：ORT 原文只说
                # `[ErrorCode:NoSuchFile] Load model ... failed. File doesn't exist`，
                # 用户不知道要去哪补，这里补一句能行动的话。
                if "NoSuchFile" in err or "doesn't exist" in err or "File not found" in err:
                    raise RuntimeError(
                        "转谱模型缺失或没下载完整：\n%s\n"
                        "  请回到「环境检测」页点「下载模型」，small / medium / large 三档都下完再试。"
                        % err)
                raise RuntimeError("AdofaiOrt 启动即退出：%s" % err)
            line = line.strip()
            if line.startswith("READY"):
                return line
        raise RuntimeError("未收到 READY（muscriptor-serve 无响应）")

    # ------------------------------------------------------------ 命令
    def _cmd(self, fields):
        self.proc.stdin.write("\t".join(str(f) for f in fields) + "\n")
        self.proc.stdin.flush()
        resp = self.proc.stdout.readline()
        if not resp:
            raise RuntimeError("AdofaiOrt 意外退出：%s"
                               % self._err_text(1500))
        resp = resp.strip()
        if resp.startswith("ERR"):
            raise RuntimeError("AdofaiOrt muscriptor: %s" % resp[3:].strip())
        return resp

    # ------------------------------------------------------------ 两个算子
    def run_conditioner(self, mel_power, t, inst_idx, ds_idx):
        """mel_power [T, melBins] f32 -> (proj [1,T,dim], inst [1,1,dim], ds [1,1,dim])。"""
        p_mel = os.path.join(self._tmp, "mel.bin")
        p_proj = os.path.join(self._tmp, "proj.bin")
        p_inst = os.path.join(self._tmp, "inst.bin")
        p_ds = os.path.join(self._tmp, "ds.bin")
        np.ascontiguousarray(mel_power, dtype=np.float32).tofile(p_mel)
        self._cmd(["cond", p_mel, t, inst_idx, ds_idx, p_proj, p_inst, p_ds])
        proj = np.fromfile(p_proj, dtype=np.float32).reshape(1, t, self.dim)
        inst = np.fromfile(p_inst, dtype=np.float32).reshape(1, 1, self.dim)
        ds = np.fromfile(p_ds, dtype=np.float32).reshape(1, 1, self.dim)
        return proj, inst, ds

    def generate(self, cond, prompt_ids, start_token, eos_id, max_new):
        """cond [1, condLen, dim] -> 完整 token 序列（prompt 回放 + 新生成，不含起始 token）。"""
        p_cond = os.path.join(self._tmp, "cond.bin")
        p_tok = os.path.join(self._tmp, "tokens.bin")
        np.ascontiguousarray(cond, dtype=np.float32).tofile(p_cond)
        prompt = list(prompt_ids or [])
        pcsv = ",".join(str(int(x)) for x in prompt) if prompt else "-"
        self._cmd(["gen", p_cond, pcsv, start_token, eos_id, max_new, p_tok])
        arr = np.fromfile(p_tok, dtype=np.int32)
        return [int(x) for x in arr]

    # ------------------------------------------------------------ 生命周期
    def close(self):
        try:
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.stdin.write("bye\n")
                    self.proc.stdin.flush()
                    self.proc.wait(timeout=8)
                except Exception:
                    self.proc.kill()
        finally:
            shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
