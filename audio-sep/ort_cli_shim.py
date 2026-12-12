# ADOFAI Diffusion | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-diffusion
# -*- coding: utf-8 -*-
"""ort_cli_shim.py — 让 Python 把 ONNX 推理外包给 C# CLI(AdofaiOrt)，从而砍掉 Python 的 onnxruntime 依赖。

隔离、可一键删除：仅在环境变量 ADOFAI_ORT_CLI=1 时启用；不设置则 Python 走原 onnxruntime 路径，
已确认正确的管线逻辑（bsr_separate 的 iSTFT+OLA、detect_onsets、门控、JSON 组装）完全不动。

接入点（在 osn1_pipeline.py / osn1_stemjson.py 的 session 获取函数里加一行）：
  - get_bsr_session   → OrtCliShim("bsr")        （single-chunk stft_real 由 C# 算，Python 仍做 OLA）
  - get_osn1_session  → OrtCliShim("onset", path)   # OSN1 全 ONNX onset 统一走 onset_net.onnx

shim.run 的接口与 onnxruntime.InferenceSession.run 对齐：
  BSR  : feed={"mix":(1,2,N)}        -> [stft_real(12,1025,F,2)]
  onset: feed={"mel":(1,6,128,T)}    -> [logits(1,T)]   （caller 取 [0][0] 得 (T,)）

注意：C# CLI 当前默认 CPU（确定性、便于逐位比对）；OnsetNet 本就 CPU 跑，bit-exact。
BSR 生产要 CUDA 提速需 onnxruntime Gpu 包 + --cuda（见 ADOFAI_ORT_CLI_CUDA）。
"""
import os
import sys
import re
import time
import threading
import subprocess
import numpy as np

# 本文件的版本号。🔴 诊断日志第一行必印它 —— 群友回传的日志里只要没有当前版本，
# 就能立刻断定「他跑的还是老程序/老补丁」，不用再靠日志格式反推（2026-11-01 踩过）。
# ⚠ 改本文件就必须同时改 `MainWindow.xaml.cs` 里的 `EngineVer`（补丁靠那个常量判断要不要下发），
#   并把这里同步成同一个号 —— 否则日志上写着旧版本，人会误判成「补丁没生效」。
SHIM_VER = "2026.11.27-2"

HERE = os.path.dirname(os.path.abspath(__file__))
# 工作室根目录：优先环境变量 ADOFAI_DIFFUSION_ROOT，其次从本脚本(位于 audio-sep/)向上一级推导。
# 这样打包成可移植文件夹后，只要保持 app-cs/audio-sep/gui/chartgen 兄弟布局即可，无需写死路径。
STUDIO_ROOT = os.environ.get("ADOFAI_DIFFUSION_ROOT")
if not STUDIO_ROOT:
    STUDIO_ROOT = os.path.dirname(HERE)   # audio-sep 的父目录 = 工作室根
STUDIO_ROOT = os.path.abspath(STUDIO_ROOT)

# C# AdofaiOrt：自包含发布后是 .exe（直接运行，无需外部 dotnet）。
# 🔴 必须按候选顺序实时解析，不能只在 import 时算一次 —— 用户可能在程序运行中才
#    点"下载运行时"，那时 cuda13/cuda118 目录才出现；常量会永远错过它。
#    实际存在的两代布局：
#      ① <root>/app-cs/out/Release/net10.0/AdofaiOrt.exe   —— 开发树 / 整目录分发
#      ② <root>/cuda13|cuda118/AdofaiOrt.exe               —— ortdownload 解压目标
#    2026-10-20 实测：②路径此前从未被查找，等于"下载完运行时仍然找不到引擎"。
_ORT_CANDIDATES = [
    os.path.join(STUDIO_ROOT, "app-cs", "out", "Release", "net10.0", "AdofaiOrt.exe"),
    os.path.join(STUDIO_ROOT, "cuda13", "AdofaiOrt.exe"),
    os.path.join(STUDIO_ROOT, "cuda118", "AdofaiOrt.exe"),
]

# 便携包里两套 CUDA 栈解压到哪（「环境检测」页下载运行时 → <包根>/cuda13 | cuda118）
_STACKS = {
    "cuda13": os.path.join(STUDIO_ROOT, "cuda13", "AdofaiOrt.exe"),
    "cuda118": os.path.join(STUDIO_ROOT, "cuda118", "AdofaiOrt.exe"),
}

_PASCAL_RE = re.compile(r"GTX\s*10\d0|GTX\s*10\d{2}|MX\d{3}|QUADRO\s*P\d|TESLA\s*P\d|TITAN\s*X")
_gpu_cache = [None]


def pick_cuda_arch(gpu_ok, gpu_name, driver):
    """这台机器该装/该用哪套 CUDA 栈：`cuda118`（10 系）或 `cuda13`。

    🔴 2026-10-31 群友翻车根因：后端 `envinfo` 从来没输出过 `cuda_arch`，前端
    `d.cuda_arch || "cuda13"` 恒等于 cuda13 ⇒ **所有人（含 GTX 10 系）都被引导下载
    CUDA 13 栈**，而 CUDA 13 已砍掉 Pascal(sm_61) ⇒ 一进 provider 初始化就
    `CUDA failure 801 / GPU=-1`，只能退回 CPU 再撞内存不足。
    魔搭上 cuda118 包一直都在，只是程序从来不去选它。

    判据两条（任一命中即 11.8）：
      ① 显卡名是 Pascal 代（GTX 10xx / MX / Quadro P / Tesla P / Titan X）；
      ② 驱动主版本 < 580（CUDA 13 要 580.65+，CUDA 11.8 只要 452+）。
    🔴 与 C# `HostApi.PickCudaArch` 同一口径，改一处必须改两处。
    """
    if not gpu_ok:
        return "cuda13"          # 没 N 卡：给默认档（界面另有「没有检测到 NVIDIA 显卡」提示）
    if _PASCAL_RE.search((gpu_name or "").upper()):
        return "cuda118"
    m = re.match(r"\s*(\d+)", driver or "")
    if m and int(m.group(1)) < 580:
        return "cuda118"
    return "cuda13"


def _gpu_info():
    """读 nvidia-smi 得到 (ok, 名称, 驱动版本, 总显存MB, 空闲显存MB)。进程内缓存。

    nvidia-smi.exe 随驱动装在 System32，驱动在就一定在 PATH 里；命令不存在 ⇒ 没装驱动。

    🔴 为什么要「空闲」而不只是「总量」（2026-10-31 实测）：分离在 CUDA 下的占用是
    **固定的一块**（约 3.2GB）—— 用 STOP_AFTER 逐段量过，跑到第 2 段就到顶，后面 12 段
    一米都不涨；把前几段挪到 CPU 跑也一样。也就是说：4G 卡（GTX 1050 Ti）**本来就跑得动**，
    真正决定成败的是「跑的时候还剩多少显存」，而不是总共有多少。
    按总量一刀切会把能跑的机器判死（上一版就是这么把 1050 Ti 全推去 CPU 的）。
    """
    if _gpu_cache[0] is not None:
        return _gpu_cache[0]
    info = (False, "", "", 0, 0)
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.free",
                            "--format=csv,noheader"],
                           capture_output=True, timeout=8)
        if r.returncode == 0:
            line = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
            if line:
                p = [x.strip() for x in line[0].split(",")]

                def _num(i):
                    m = re.match(r"(\d+)", p[i]) if len(p) > i else None
                    return int(m.group(1)) if m else 0

                info = (True, p[0] if p else "", p[1] if len(p) > 1 else "",
                        _num(2), _num(3))
    except Exception:
        pass
    _gpu_cache[0] = info
    return info


# 分离（bsr-stft）在 CUDA 下的实测峰值增量：RTX 4070 Laptop / ORT 1.30 / g2 档 14 段，
# 13.35s 一块，`arena_extend_strategy=kSameAsRequested` 时为 3235 MB（默认翻倍扩张时 3253）。
# ⚠ 这个数**不随段数变化**：26 段档实测 3040，只少 195MB，不值得为它多带一套 676MB 模型。
BSR_CUDA_PEAK_MB = 3235
# 峰值之外还要留点给桌面合成/浏览器（跑的时候系统自己也在吃显存）⇒ 低于这个空闲量就别试。
MIN_SEP_FREE_MB = 3600


def vram_mb():
    """显卡总显存（MB）；没有 N 卡或读不到返回 0。"""
    return _gpu_info()[3] if _gpu_info()[0] else 0


def vram_free_mb():
    """此刻还能用的显存（MB，已扣掉桌面/浏览器占用）；读不到返回 0。"""
    return _gpu_info()[4] if _gpu_info()[0] else 0


def sep_vram_ok():
    """现在这块显存够不够跑 CUDA 分离。读不到空闲量时保守放行（宁可试一次）。

    🔴 判据是「跑的时候还剩多少」——nvidia-smi 的 memory.free。4G 卡空闲时通常还剩
    3.7~3.9GB，够；开了浏览器/视频会掉到 3.3GB 以下，这时才该退回 CPU。
    而且退回 CPU 只是慢，不是失败：界面会告诉用户关掉占显存的程序就能走显卡。
    """
    if not _gpu_info()[0]:
        return False
    free = vram_free_mb()
    if free <= 0:
        return True
    return free >= MIN_SEP_FREE_MB


# CPU 分离的实测峰值（2026-11-01 本机 RTX 4070 机器、AdofaiOrt CPU、g2 档 14 段）：
#   峰值工作集 4315MB / 峰值提交 4465MB（13.35s 一段音频）。
#   逐段量过：k=1 → 554MB、k=2 → 2509MB、k=4 → 2834MB、k=8 → 3393MB、k=14 → 4315MB。
#   🔴 **不是配置问题**：关 CPU arena(4315) / 关 mempattern(4316) / BASIC 优化(4315) 三点实测
#   一模一样 ⇒ 这是图里真实活着的特征图，调会话参数省不出来。
#   也**不是显存那条判据的类比**：这里吃的是内存条，必须单独告诉用户。
CPU_SEP_PEAK_MB = 4400
# 走显卡时同一段音频的**内存条**峰值（2026-11-01 实测同一台 4070 机器）：
#   峰值工作集 2821MB（提交 6065MB 里含显存映射，不是内存条占用）、10.1s；
#   对比 CPU 4315MB / 37.4s ⇒ 走显卡不但快 3~4 倍，**还少占约 1.5GB 内存**。
GPU_SEP_PEAK_MB = 2900


def _sys_mem_mb():
    """(总内存, 可用内存) MB。用 GlobalMemoryStatusEx，不依赖 psutil（包里没有）。"""
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        m = _MS()
        m.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return int(m.ullTotalPhys // 1048576), int(m.ullAvailPhys // 1048576)
    except Exception:
        pass
    return 0, 0


def _env_report():
    """一份「这台机器现在什么状况」的速写，写进 ort_cli_*.log 的抬头。

    🔴 为什么值得写：2026-11-01 两位群友的日志里只有 CMD 和 ORT 英文，卡型号、驱动、
    内存、装的是哪套栈**一个都没有** ⇒ 只能猜是「卡太老」还是「驱动太旧」。
    贴一张日志就能定档，不用来回问。

    🔴🔴 2026-11-01 四修（主人：「日志写得和屎一样」）：光有环境还不够，还要能一眼看出
    ① 他跑的是哪一版（补丁到底有没有生效）② 该装哪套、装的是哪套 ③ 这次为什么没走显卡。
    故加上 shim/引擎版本、engine_ver.txt、引擎文件本身、以及相关环境变量。
    """
    gpu_ok, name, drv, total, free = _gpu_info()
    cc = gpu_cc()
    have = _installed_arch()
    need = wanted_arch()
    tot, avail = _sys_mem_mb()
    exe = resolve_ort_dll()
    if sep_cc_ok(have):
        cc_line = "本机算力 %s | 这套(%s)要 %s ⇒ 够 | 走显卡: 可行" % (
            _cc_txt(cc), have or "内置", _cc_txt(min_cc_for(have)))
    elif sep_cc_ok_any():
        cc_line = ("本机算力 %s | 这套(%s)要 %s ⇒ 用不上 | 换 %s 能用显卡" % (
            _cc_txt(cc), have or "内置", _cc_txt(min_cc_for(have)), need))
    else:
        cc_line = "本机算力 %s | 两套最低要 %s ⇒ 都用不上（只能处理器）" % (
            _cc_txt(cc), _cc_txt(MIN_SEP_CC))
    lines = [
        "shim     : %s" % SHIM_VER,
        "enginever: cuda13=%s cuda118=%s（该用 %s）"
        % (_engine_ver("cuda13"), _engine_ver("cuda118"), need),
        "gpu      : %s | 驱动 %s | 显存 %dMB(空闲 %dMB)"
        % ((name or "有卡但读不到名字") if gpu_ok else "未检测到 NVIDIA 显卡", drv or "-", total, free),
        "compute  : %s" % cc_line,
        "arch     : 已装=%s | 该装=%s | any_ok=%s"
        % (have or "内置(完整包/开发树)", need, sep_cc_ok_any()),
        "ram      : 总 %dMB / 可用 %dMB | CPU 分离约需 %dMB / GPU 约 %dMB"
        % (tot, avail, CPU_SEP_PEAK_MB, GPU_SEP_PEAK_MB),
        "engine   : %s" % _file_note(exe),
        "env      : ADOFAI_ORT_CLI=%s CUDA=%s ARCH=%s FORCE=%s"
        % (os.environ.get("ADOFAI_ORT_CLI", "-"),
           os.environ.get("ADOFAI_ORT_CLI_CUDA", "-"),
           os.environ.get("ADOFAI_ORT_ARCH", "-") or "(自动)",
           os.environ.get("ADOFAI_ORT_FORCE_CUDA", "-")),
    ]
    return "\n".join(lines)


# ── 显卡算力：比「装了哪套栈」更根本的一道门槛 ────────────────────────────
# 🔴🔴 2026-11-01 群友 GT 730 实测：他装的**就是 cuda118 栈**，仍然
#    `CUDNN failure 6: CUDNN_STATUS_ARCH_MISMATCH`。核对两套包的内核下限：
#    cuda118 = sm_60、cuda13 = sm_70（见 MEMORY 铁律 G 的 sm 扫描记录）；
#    而 GT 730 只有 sm_21(Fermi GF108) 或 sm_35(Kepler GK208) —— **两套都够不着**。
#    ⇒ 对这张卡「装错栈」的解释不成立，装对了也跑不了。必须按算力拦，不能按栈拦。
#
# 🔴🔴 2026-11-01 二修（两份群友日志 `cudaGetDeviceCount` 801）：门槛**必须按栈分**，
#    不能只留一个 60。用 `_scan_sm.py` 直接扫两套引擎的 cubin：
#        cuda118 → sm [60, 61, 70, 75, 80, 86, 89]
#        cuda13  → sm [70, 75, 80, 86, 89, 90]      ← 没有 Pascal，最低 sm_70
#    上一版拿 60 当唯一门槛 ⇒ Pascal 卡（sm_61）**在跑 cuda13 时被判为"够"**，
#    于是照样 `--cuda` 去撞 801，白等一轮还刷一屏英文。
#    现在：门槛跟着「实际加载的那套栈」走。
MIN_SEP_CC = 60          # 两套里最低的（cuda118）；读不到栈时的保守值
MIN_SEP_CC_BY_ARCH = {"cuda13": 70, "cuda118": 60}
_cc_cache = [None]

# 老卡型号兜底（NVML 与 nvidia-smi 都拿不到算力时才用）。全部低于 sm_60：
# Fermi(2.x) / Kepler(3.x) / Maxwell(5.x)。
# 🔴 `GT\s*(?!10)\d{3}` 必须排除 10 开头 —— GT 1030 是 Pascal(sm_61)，能跑。
_OLD_GPU_RE = re.compile(
    r"GTX\s*(?:4\d{2}|5\d{2}|6\d{2}|7\d{2}|8\d{2}|9\d{2})"   # Fermi ~ Maxwell
    r"|GT\s*(?!10)\d{3}"                                     # GT 210 … GT 740
    r"|GTS\s*\d{3}"
    r"|GTX\s*TITAN\b"
    r"|QUADRO\s*[KM]\d"
    r"|TESLA\s*[KM]\d")


def _cc_nvml():
    """直接问驱动要算力（NVML，R418 起就有，老驱动照样支持）。拿不到返回 0。"""
    if os.name != "nt":
        return 0
    try:
        import ctypes
        from ctypes import byref, c_int, c_void_p
        nv = ctypes.WinDLL("nvml.dll")
        nv.nvmlInit_v2.restype = c_int
        if nv.nvmlInit_v2() != 0:
            return 0
        dev = c_void_p()
        nv.nvmlDeviceGetHandleByIndex_v2.restype = c_int
        if nv.nvmlDeviceGetHandleByIndex_v2(0, byref(dev)) != 0:
            return 0
        ma, mi = c_int(), c_int()
        nv.nvmlDeviceGetCudaComputeCapability.restype = c_int
        if nv.nvmlDeviceGetCudaComputeCapability(dev, byref(ma), byref(mi)) != 0:
            return 0
        return ma.value * 10 + mi.value
    except Exception:
        return 0


def gpu_cc():
    """本机显卡算力整数（86 = 8.6）；拿不到返回 0（未知）。

    三级依次尝试，越前越准：
      ① NVML —— 直接问驱动（47x 那种老驱动也支持）；
      ② nvidia-smi 的 compute_cap 字段（要 5xx 以上驱动才有）；
      ③ 型号兜底 —— 认出是 Fermi/Kepler/Maxwell 就判 50（够不到 sm_60）。
    0 表示「不知道」，调用方**不许**把它当「不行」—— 否则真机读不到就会把好卡赶去 CPU。
    """
    if _cc_cache[0] is not None:
        return _cc_cache[0]
    cc = _cc_nvml()
    if cc <= 0:
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
                capture_output=True, timeout=8)
            if r.returncode == 0:
                m = re.match(r"\s*(\d+)\.(\d+)", (r.stdout or b"").decode("utf-8", "replace"))
                if m:
                    cc = int(m.group(1)) * 10 + int(m.group(2))
        except Exception:
            pass
    if cc <= 0 and _OLD_GPU_RE.search((_gpu_info()[1] or "").upper()):
        cc = 50                      # 认得的老卡：低于 sm_60
    _cc_cache[0] = cc
    return cc


def min_cc_for(arch=None):
    """这套栈要求的最低算力。

    `arch` 空 = 开发树 / 完整包自带的引擎（配的是 cuda13 那批原生 dll）⇒ 按 70 算，
    不能因为「名字里没写 cuda13」就当它没门槛。
    """
    a = (arch if arch is not None else _installed_arch()) or "cuda13"
    return MIN_SEP_CC_BY_ARCH.get(a, MIN_SEP_CC_BY_ARCH["cuda13"])


def sep_cc_ok(arch=None):
    """这张卡能不能跑**指定的那套栈**。算力读不到（0）按「够」处理。

    🔴 `arch` 必须是「实际会加载的那套」，不能只问「这张卡行不行」——
    同一张 Pascal 卡配 cuda118 能跑、配 cuda13 必挂 801。
    """
    cc = gpu_cc()
    return True if cc <= 0 else cc >= min_cc_for(arch)


def sep_cc_ok_any():
    """这张卡**有没有任何一套**栈跑得动（按门槛最低的 cuda118 算）。

    用来区分两种完全不同的处境：
      · 两套都不行 ⇒ 别折腾了，换哪套都没用（GT 730）；
      · 只有现在这套不行 ⇒ 换 cuda118 就能真用上显卡（Pascal 装成 cuda13）。
    """
    cc = gpu_cc()
    return True if cc <= 0 else cc >= MIN_SEP_CC


def wanted_arch():
    """本机应该用哪套栈（可用 ADOFAI_ORT_ARCH 强制覆盖，仅供排查）。"""
    force = os.environ.get("ADOFAI_ORT_ARCH", "").strip()
    if force in ("cuda13", "cuda118"):
        return force
    return pick_cuda_arch(*_gpu_info()[:3])


def arch_of_path(exe):
    """某个 AdofaiOrt 属于哪套栈：`cuda13` / `cuda118` / ""（开发树布局，栈内置 cuda13 内核）。"""
    d = os.path.basename(os.path.dirname(os.path.abspath(exe)))
    return d if d in ("cuda13", "cuda118") else ""


def _installed_arch():
    """当前解析到的运行时属于哪套栈。"""
    return arch_of_path(resolve_ort_dll())


def _cc_txt(cc):
    """61 → "6.1"；0（读不到）→ "未知"。"""
    return ("%d.%d" % (cc // 10, cc % 10)) if cc > 0 else "未知"


def _arch_advice():
    """显卡加速起不来时，直接告诉用户「该装哪套、现在装的是哪套」。

    这句话存在的意义：2026-10-31 群友只拿到一屏 ORT 英文，谁也看不出「该去下 CUDA 11.8」。
    """
    gpu_ok, name, drv, _total, _free = _gpu_info()
    if not gpu_ok:
        return ("这台电脑没检测到 NVIDIA 显卡（或驱动没装），只能走 CPU —— "
                "再下载 CUDA 运行时也不会有显卡加速。")
    have = _installed_arch()
    if not sep_cc_ok(have):
        # 🔴 算力不够是**硬门槛**，必须排在「显存不够」和「装错栈」前面：
        #    GT 730 这类卡改用其它栈、关掉浏览器、重装驱动，一样跑不了，
        #    而错的建议会让人白下 900MB 运行时再失败一次（2026-11-01 群友）。
        if not sep_cc_ok_any():
            return ("你这张卡是 %s —— 显卡加速最低要算力 6.0（GTX 10 系那一代），这张卡够不到，"
                    "换哪套运行时都用不上，程序会自动改用处理器来做，"
                    "能正常出谱（慢一些）。不用重装驱动，也不用再下那个几百 MB 的运行时。"
                    % name)
        # 🔴 2026-11-01 二修：这张卡**换一套就能用**（Pascal 装成了 cuda13 的典型处境）。
        #    上一版这里一律说「换哪套都用不上」，等于把本来还能救的用户劝退成 CPU。
        if os.path.isfile(_STACKS["cuda118"]):
            return ("你这张卡是 %s（驱动 %s）—— 现在这套运行时要求算力 %s 起，你的卡是 %s，"
                    "差了一代所以起不来。能用的 CUDA 11.8 那套已经在这台机器上了，"
                    "下一次开始就会自动切过去，之后分离就能用显卡跑（快 3~4 倍）。"
                    % (name, drv, _cc_txt(min_cc_for(have)), _cc_txt(gpu_cc())))
        return ("你这张卡是 %s（驱动 %s）—— 现在装的那套运行时用不了这张卡"
                "（它只支持算力 %s 以上），换成 CUDA 11.8 那套就能用。"
                "到「环境检测」页点「下载适配运行时」（会自动选 11.8），装好再点开始，"
                "之后分离就走显卡（快 3~4 倍、还省约 1.5GB 内存）。"
                % (name, drv, _cc_txt(min_cc_for(have))))
    if not sep_vram_ok() and vram_free_mb() > 0:
        # 显卡在、栈可能也对，但**此刻**剩下的显存装不下分离（浏览器/视频/游戏在吃）
        return ("你这张卡是 %s，现在只剩 %d MB 空闲显存 —— 分离要占用约 %d MB。"
                "把浏览器、视频、游戏先关掉再点一次，就能用显卡跑（快很多）。"
                "这台机器不做别的时显存是够的。"
                % (name, vram_free_mb(), BSR_CUDA_PEAK_MB))
    need = pick_cuda_arch(gpu_ok, name, drv)
    label = {"cuda13": "CUDA 13 栈", "cuda118": "CUDA 11.8 栈"}
    if have and have != need:
        return ("你这张卡是 %s（驱动 %s），要装「%s」，但现在装的是「%s」——"
                "请到「环境检测」页重新点「下载适配运行时」（现在会自动选对的那套）。"
                % (name, drv, label[need], label[have]))
    return ("你这张卡是 %s（驱动 %s），该用的栈已经装好了，但仍起不来 —— "
            "多半是显卡驱动太旧，请到 NVIDIA 官网更新驱动后重试。" % (name, drv))


def _stack_ok(k):
    """这套栈的内核能不能驱动这张卡。算力读不到时放行（宁可试一次）。"""
    cc = gpu_cc()
    return cc <= 0 or cc >= MIN_SEP_CC_BY_ARCH.get(k, MIN_SEP_CC)


def resolve_ort_dll():
    """返回当前实际可用的 AdofaiOrt 路径（环境变量优先，其次按「显卡能跑的那套」找）。

    🔴 顺序不能写死 cuda13 在前：两套栈共存时（10 系用户先被引导下了 13、后来补装 11.8），
    写死顺序会让补装的那套永远用不上，症状与「压根没补装」一模一样。
    🔴 2026-11-01 二修：也不能把「用不上的那套」当后备。上一版在「该用的没装」时会退到
    另一套——哪怕那套对这张卡根本不可用（Pascal + cuda13）⇒ `cudaGetDeviceCount` 801，
    白撞一轮。现在先用 `_stack_ok` 把「这张卡吃得下」的栈筛出来再挑。
    """
    override = os.environ.get("ADOFAI_ORT_CLI_DLL", "")
    if override:
        return override
    arch = wanted_arch()
    other = "cuda13" if arch == "cuda118" else "cuda118"
    order = [arch, other]
    usable = [k for k in order if _stack_ok(k)]
    pick_from = usable or order        # 两套都用不上：保持原顺序，让 _call 直接走 CPU 并说清原因
    dev = _ORT_CANDIDATES[0]                     # 开发树 / 整目录分发（完整包）
    # 🔴 完整包自带一份引擎，但它配的是 cuda13 那套原生 dll（sm_70+，无 Pascal kernel）。
    #    10 系用户即便已装好 cuda118 栈，也会被这条 dev 路径抢走 ⇒ 照旧加载 cuda13 原生
    #    dll ⇒ CUDA failure 801 / GPU=-1，症状与「压根没装 11.8 栈」一模一样
    #    （2026-10-31 复盘群友日志发现的第二处同源根因）。
    #    规则：118 档「栈已装」⇒ 栈优先；卡吃不下 cuda13 ⇒ 栈优先；其他情况 dev 优先
    #    （开发树行为逐位不变）。
    if (os.path.isfile(dev) and "cuda13" in pick_from
            and not (arch == "cuda118" and os.path.isfile(_STACKS["cuda118"]))):
        return dev
    for k in pick_from:
        if os.path.isfile(_STACKS[k]):
            return _STACKS[k]
    # 🔴 卡吃得下的那套没装：退回「装了的那套」，**不许**报「推理引擎缺失」——
    #    引擎本身跑 CPU 完全正常，只是不能用显卡。`_call` 会按 arch 把 --cuda 关掉。
    #    否则完整包用户（Pascal + 自带 cuda13 内核引擎）会从「慢但能出谱」直接变成「打不开」。
    for k in order:
        if os.path.isfile(_STACKS[k]):
            return _STACKS[k]
    if os.path.isfile(dev):
        return dev
    return _STACKS["cuda13"]     # 报错信息仍指向主布局，便于用户对照排查


ORT_DLL = resolve_ort_dll()
ORT_META = os.environ.get("ADOFAI_ORT_META",
                          os.path.join(HERE, "onnx_poc", "_split_meta_g2.json"))
# DOTNET 仅在 ORT_DLL 仍是 .dll（非自包含）时作为宿主使用；.exe 自包含时不需它。
DOTNET = os.environ.get("ADOFAI_DOTNET", "dotnet")
ORT_CLI_ENABLED = os.environ.get("ADOFAI_ORT_CLI", "0").strip() in ("1", "true", "True")
ORT_CLI_CUDA = os.environ.get("ADOFAI_ORT_CLI_CUDA", "1").strip() in ("1", "true", "True")

_TMP = os.path.join(HERE, "onnx_poc", "_cli_tmp")   # D 盘临时，绝不碰 C 盘
os.makedirs(_TMP, exist_ok=True)
_counter = [0]

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _clean(s):
    """剥掉 ANSI 转义：ORT/CLI 带色的输出若原样送进界面，会渲染成 `[31m` / `Djm` 之类乱码。"""
    return _ANSI.sub("", s or "").replace("\x00", "")


def _classify(text):
    """把 ORT 原话归成三类，供上层说人话：cuda（显卡加速不可用） / mem（内存不足） / other。

    🔴 2026-10-31 群友实测踩坑：CPU 兜底段的日志里带 `useCuda=False`，其中的 "cuda" 命中
    显卡分支 ⇒ 明明是「申请 139MB 内存失败」，却被判成「显卡不可用」，于是那条写好的
    中文「内存不足」提示永远走不到，用户只看到一屏 ORT 英文。
    故：① 先把 usecuda 从文本里剔掉；② **内存不足优先判**（它是最具体的结论）。
    """
    t = (text or "").lower().replace("usecuda", "")
    # 🔴 2026-11-01 群友 14:36 日志：CPU 分离挂在一句
    #    `Transpose node ... Status Message: bad allocation`（C++ std::bad_alloc 的说法，中间是空格），
    #    原来只收 `bad_alloc`（下划线）⇒ 落到 "other" ⇒ 界面只说「其它错误」，
    #    内存不足这件事完全没传达出去。改成 `bad alloc`，两种写法都收。
    if any(k in t for k in ("failed to allocate memory", "allocate memory", "out of memory",
                            "bad alloc", "bad_alloc", "insufficient memory", "not enough memory")):
        return "mem"
    if any(k in t for k in ("cudagetdevicecount", "cuda failure 801", "insufficient driver",
                            "no cuda-capable device", "which is missing", "error 126",
                            "onnxruntime_providers_cuda", "cudaerror", "device_id", "cuda",
                            # 🔴 "ARCH_MISMATCH" 里没有 "cuda" 字面（是 "cudnn"），漏掉会归到
                            # "other" ⇒ 界面只剩一句「分离失败。」，2026-11-01 群友就是这症状。
                            "cudnn", "arch_mismatch")):
        return "cuda"
    return "other"


def _fail(first, second, advice, log_hint):
    """把 CLI 失败包成一句能行动的中文。

    分两类（2026-10-31 群友截图里就是一整屏 ORT 英文，谁看都懵）：
      · 内存不足 —— 说清要多少、先关什么；
      · 其它 —— 说清显卡加速为什么没起来、该装哪套栈，**原文只留最后两行**。
    """
    detail = second or first
    cls = _classify(detail)
    if cls == "mem":
        tot, avail = _sys_mem_mb()
        gpu_ok, gpu_name = _gpu_info()[0], _gpu_info()[1]
        # 🔴🔴 2026-11-01 三修（群友 GTX 1050 Ti）：这一段**必须先把显卡摆到第一句**。
        #    上一版开头是「内存不够 → 先关程序」，结尾还建议「加内存条 / 换 16GB 机器」。
        #    可那台机器有张吃得住 cuda118 的卡（Pascal sm_61），走显卡分离只用 2900MB
        #    内存、还快 3~4 倍 —— 等于让人掏钱买内存，去绕开一个「换套运行时」就好的问题。
        #    顺序错了，用户会以为自己的机器不行。
        can_gpu = gpu_ok and sep_cc_ok_any() and not sep_cc_ok()
        msg = ["分离没跑成：现在只能用处理器跑，而处理器跑一首歌约需 %d MB 空闲内存，"
               "这台机器腾不出来。" % CPU_SEP_PEAK_MB]
        if can_gpu:
            msg.append("→ 这台机器的显卡（%s）本来就能跑显卡加速，只是装的那套运行时用不上它。"
                       "换成 CUDA 11.8 那套之后，分离只用约 %d MB 内存、速度快 3~4 倍 —— "
                       "比关程序、加内存都直接。到「环境检测」页点「下载适配运行时」即可"
                       "（会自动选 11.8），装好后再点开始。"
                       % (gpu_name, GPU_SEP_PEAK_MB))
            if tot > 0:
                msg.append("→ 参考：这台机器总内存 %d MB，现在可用 %d MB。" % (tot, avail))
        else:
            msg.append("→ 先关掉浏览器、游戏、网盘/下载器等占内存的程序，留出 %d MB 再点一次。"
                       % CPU_SEP_PEAK_MB)
            if tot > 0:
                # 🔴 把真实数字摆出来：是「关个浏览器就够」还是「这台机器根本不够」，一眼能分。
                msg.append("→ 这台机器总内存 %d MB，现在可用 %d MB。" % (tot, avail))
                if tot < CPU_SEP_PEAK_MB + 4000:
                    msg.append("→ 内存偏小：就算把程序都关掉也未必够，建议加内存条，或换一台 16 GB 以上的机器。")
        # 🔴 can_gpu 时第一句已经说清「换 11.8 + 去哪儿点」，advice 是同一件事再说一遍
        #    （实测输出就是这样连着重复两段），去掉。
        if advice and not can_gpu:
            msg.append("→ " + advice)
        if second and _classify(first) == "cuda":
            msg.append("（本机显卡加速也没起来，被自动降到 CPU，所以内存压力更大。）")
        return RuntimeError("\n".join(msg) + (log_hint or ""))

    msg = ["分离失败：显卡加速没能起来，改用 CPU 也没成功。" if (second and cls == "cuda")
           else "分离失败。"]
    if advice:
        msg.append("→ " + advice)
    tail = [x for x in (detail or "").splitlines() if x.strip()][-2:]
    if tail:
        msg.append("技术细节（反馈时贴这两行即可）：\n" + "\n".join(tail))
    return RuntimeError("\n".join(msg) + (log_hint or ""))


# ── 诊断日志 ──────────────────────────────────────────────────────────────
# 🔴🔴 2026-11-01 四修（主人原话：「你能不能完善一下日志的写出功能，看你这日志写的和屎一样」）：
#    旧版只记 `CMD / RC / raw stdout / raw stderr` 四段，且**只在失败时**写。于是：
#      · 群友那份日志里没有任何环境信息，卡型号/驱动/内存/装的哪套栈一个都没有 ⇒ 只能猜；
#      · 没有结论，只有 ORT 英文尾巴，非专业用户看不出"其实是内存不够"；
#      · 没有耗时、没有峰值内存 ⇒ "一首 90 秒"到底是显卡慢还是根本走了 CPU，无从判断；
#      · 成功的那一次一行都不留，出问题想对比"以前能跑多快"没有基线；
#      · 40 块分离各写一个文件（还是一堆 ANSI 转义），翻起来像垃圾堆。
#    现在：**一次进程运行 = 一个日志文件**，抬头写全环境，每次调用追加一段
#    「参数 / 判定（为什么走显卡或处理器）/ 命令 / 结果 / 耗时 / 峰值内存 / 输出（已剥色）/ 结论」。
_LOG_KEEP = 30
_LOG = {"path": None, "head": False, "n": 0, "gpu": 0, "cpu": 0, "sec": 0.0}


def _log_summary():
    """进程退出时写一段小结：一共跑了几次、几次显卡几次处理器、累计多久。

    🔴 主人问「他说一首 90 秒，是不是搞成 CPU 了」时，最想要的就是这一句 ——
    单条记录只能看到某一块的耗时，小结能直接说清「整首都在处理器上跑」。
    """
    if not _LOG["head"]:
        return
    n = _LOG["gpu"] + _LOG["cpu"]
    if n <= 0:
        return
    _log("=" * 72)
    _log("本次运行小结：共 %d 次调用（显卡 %d 次 / 处理器 %d 次），累计 %.1f 秒"
         % (n, _LOG["gpu"], _LOG["cpu"], _LOG["sec"]))
    if _LOG["cpu"] and not _LOG["gpu"]:
        if sep_cc_ok_any() and not sep_cc_ok():
            _log("说明：本次全部走处理器 —— 显卡本身够用，是装的那套运行时用不上它，"
                 "换成 %s 就能提速 3~4 倍" % wanted_arch())
        elif not sep_cc_ok_any():
            _log("说明：本次全部走处理器 —— 这张卡的算力够不到任何一套 CUDA 运行时，属正常降级")
    _log("=" * 72)


def _engine_ver(arch):
    """这套运行时目录里 engine_ver.txt 的内容（我们下发的引擎补丁版本）。

    🔴 这是判断「补丁到底有没有落到他机器上」的唯一直接证据：
    群友日志里 engine_ver 比程序里的目标版本旧 ⇒ 他还没换程序，不用再猜。
    三种「没有」要分开说，否则看不出是没装还是装了旧版：
      · 目录里连 AdofaiOrt.exe 都没有 → 未安装
      · 有引擎但没有版本标记 → 旧版(无标记)
    """
    try:
        d = os.path.join(STUDIO_ROOT, arch or "cuda13")
        if not os.path.isfile(os.path.join(d, "AdofaiOrt.exe")):
            return "未安装"
        p = os.path.join(d, "engine_ver.txt")
        with open(p, "r", encoding="utf-8") as fh:
            return fh.read().strip() or "空"
    except FileNotFoundError:
        return "旧版(无标记)"
    except Exception:
        return "读不到"


def _file_note(p):
    """文件一行速写：路径 | 大小 | 修改时间。缺失时明确写「不存在」。"""
    if not p:
        return "-"
    try:
        st = os.stat(p)
        return "%s | %.1fMB | %s" % (p, st.st_size / 1048576.0,
                                     time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)))
    except Exception:
        return "%s | 不存在" % p


def _log_path():
    """本次运行（本进程）的日志路径，首次调用时确定；失败返回 None。"""
    if _LOG["path"] is not None:
        return _LOG["path"] or None
    try:
        d = os.path.join(STUDIO_ROOT, "output", "logs")
        os.makedirs(d, exist_ok=True)
        # 只留最近 N 个，避免几十首歌把 output/logs 堆成几百 MB
        old = []
        for f in os.listdir(d):
            if f.startswith("ort_cli_") and f.endswith(".log"):
                fp = os.path.join(d, f)
                try:
                    old.append((os.path.getmtime(fp), fp))
                except OSError:
                    pass
        old.sort()
        for _m, fp in old[:max(0, len(old) - _LOG_KEEP + 1)]:
            try:
                os.remove(fp)
            except OSError:
                pass
        _LOG["path"] = os.path.join(
            d, "ort_cli_%s_p%d.log" % (time.strftime("%Y%m%d_%H%M%S"), os.getpid()))
    except Exception:
        _LOG["path"] = ""
    return _LOG["path"] or None


def _log(text):
    """往本次运行的日志追加（每次开关文件：中途崩溃也能留下已经写好的部分）。"""
    p = _log_path()
    if not p:
        return
    try:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")
    except Exception:
        pass


def _log_header():
    """抬头只写一次：这一版是干什么的、这台机器什么状况。"""
    if _LOG["head"]:
        return
    _LOG["head"] = True
    try:
        import atexit
        atexit.register(_log_summary)      # 进程退出时补一段「本次跑了什么」的小结
    except Exception:
        pass
    _log("=" * 72)
    _log("ADOFAI Diffusion · 分离/转谱 诊断日志")
    _log("时间     : %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    _log("用途     : 出问题时把整个文件发回即可（不含个人文件内容）")
    _log("-" * 72)
    _log(_env_report())
    _log("=" * 72)


def _log_call_start(tag, args, decision, note=""):
    """一次 CLI 调用开写：参数、为什么这么选、实际命令。"""
    _log_header()
    _LOG["n"] += 1
    _log("")
    _log("-" * 72)
    _log("[%d] %s  开始" % (_LOG["n"], time.strftime("%H:%M:%S")))
    _log("任务     : %s" % tag)
    _log("参数     : %s" % args)
    _log("判定     : %s" % decision)
    if note:
        _log("说明     : %s" % note)
    return _LOG["n"]


def _log_call_end(no, rc, sec, peak_mb, out, err, verdict="", kind=""):
    """一次 CLI 调用收尾：结果、耗时、峰值内存、输出（已剥色）、结论。"""
    if kind:
        _LOG[kind] = _LOG.get(kind, 0) + 1
        _LOG["sec"] += sec or 0.0
    _log("结果     : %s  rc=%d  耗时 %.1fs  峰值内存 %s"
         % ("成功" if rc == 0 else "失败", rc, sec,
            ("%.0fMB" % peak_mb) if peak_mb > 0 else "未采到（进程太快）"))
    if verdict:
        _log("结论     : %s" % verdict)
    body = _clean((out or "") + (("\n" + err) if err else "")).strip()
    if body:
        _log("输出     :")
        for line in body.splitlines():
            _log("  | " + line)
    _log("-" * 72)


def _tmp(name):
    _counter[0] += 1
    return os.path.join(_TMP, f"{name}_{_counter[0]}.bin")


def _rm(path):
    """删临时文件（best-effort）。2026-10-18：run() 曾只写不删，
    每次推理留 ~113MB，跑几十次端到端能积几个 GB —— 磁盘账铁律下必须清。

    🔴 `ADOFAI_KEEP_TMP=1` 时只记账不删：**仅供排查**。40 块分离要删上百个
    临时 bin，某些受限环境（如自动化工具对删除次数有配额）会把正常链路打断，
    报成「OSN1 采点失败 rc=1」——那时设这个变量即可跑完全程，事后手动清
    `audio-sep/onnx_poc/_cli_tmp/`。正常使用**绝不要**设。
    """
    if os.environ.get("ADOFAI_KEEP_TMP"):
        return
    try:
        os.remove(path)
    except OSError:
        pass


def _cuda_bin_dirs():
    """定位 CUDA13/cuDNN9 运行时 dll 目录，注入子进程 PATH 使 C# 的 CUDA EP 能加载 cublas/cudnn。

    降级顺序（铁律级根因）：
    ① 显式覆盖 ADOFAI_CUDA_BIN；
    ② 嵌入式 python 的 site-packages（runtime 内无 nvidia 包，通常命中不了，仅作兜底）；
    ③ AdofaiOrt 所在目录（<root>/app-cs/out/Release/net10.0/，DeployCudaNative 已把全套
       CUDA 运行时拷到此目录）。自包含 .exe 模式下 native dll 也会优先从 exe 自身目录加载，
       但 CUDA EP 解析 cudnn 仍依赖 PATH，故必须把该目录注入子进程 PATH。"""
    dirs = []
    override = os.environ.get("ADOFAI_CUDA_BIN", "")
    if override:
        dirs += [d for d in override.split(";") if d]
    sp = getattr(sys, "prefix", "")
    if sp:
        cand = [
            os.path.join(sp, "Lib", "site-packages", "nvidia", "cu13", "bin", "x86_64"),
            os.path.join(sp, "Lib", "site-packages", "nvidia", "cudnn", "bin"),
        ]
        for c in cand:
            if os.path.isdir(c):
                dirs.append(c)
    # ③ AdofaiOrt 所在目录兜底（DeployCudaNative 已部署全套 CUDA 运行时到此目录；
    #    ortdownload 落盘的 cuda13/cuda118 目录里同样自带这些 dll）。
    _exe = resolve_ort_dll()
    if _exe:
        root = os.path.dirname(os.path.abspath(_exe))
        if root and os.path.isdir(root):
            dirs.append(root)
    # 去重保序
    seen, out = set(), []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


_CUDA_DEAD = False   # 本进程内 CUDA 已试失败 ⇒ 后续调用一律直接走 CPU（不白等）


def _watch_peak(pid, stop, out):
    """后台采样子进程的峰值工作集（MB）。

    🔴 为什么要它：主人看到「一首 90 秒」时，第一反应是「是不是搞成 CPU 了」——
    光有耗时说不清，配上峰值内存一眼就能分：CPU 约 4.3GB、显卡约 2.8GB。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32")
        psapi = ctypes.WinDLL("psapi")
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x0400 | 0x0010, False, int(pid))
        if not h:
            return
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        while not stop.is_set():
            if psapi.GetProcessMemoryInfo(ctypes.c_void_p(h), ctypes.byref(pmc), pmc.cb):
                mb = pmc.PeakWorkingSetSize / 1048576.0
                if mb > out[0]:
                    out[0] = mb
            stop.wait(0.15)
        k32.CloseHandle(ctypes.c_void_p(h))
    except Exception:
        pass


class _RunResult:
    """subprocess.CompletedProcess 的替身，多带耗时与峰值内存。"""
    __slots__ = ("returncode", "stdout", "stderr", "sec", "peak_mb")

    def __init__(self, rc, out, err, sec, peak_mb):
        self.returncode = rc
        self.stdout = out
        self.stderr = err
        self.sec = sec
        self.peak_mb = peak_mb


def _spawn(base, with_cuda, env):
    """跑一次 AdofaiOrt，返回 _RunResult（含耗时、峰值内存）。

    用 Popen 而不是 subprocess.run，只为能挂一个采样线程量峰值内存 ——
    CPU 与显卡的峰值差 1.5GB，是判断「到底走的哪条路」最硬的证据。
    """
    cmd = base + (["--cuda"] if with_cuda else [])
    # 字节模式读取：dotnet 宿主在管道重定向时可能向 stdout/stderr 写入非 UTF-8 字节
    # （首次运行提示按系统代码页编码），text=True 会直接抛 UnicodeDecodeError。
    # 数据一律走文件 IO，这里只负责失败诊断，故用 errors="replace" 安全解码。
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    peak = [0.0]
    stop = threading.Event()
    th = None
    if os.name == "nt":
        th = threading.Thread(target=_watch_peak, args=(p.pid, stop, peak))
        th.daemon = True
        th.start()
    t0 = time.time()
    out, err = p.communicate()
    sec = time.time() - t0
    stop.set()
    if th is not None:
        th.join(timeout=1.5)
    return _RunResult(p.returncode, out, err, sec, peak[0])


def _call(args):
    """执行 AdofaiOrt，返回 CLI 的 stdout。

    🔴 设计要点（2026-09-27 群友 rc=1 → 9-27 真机两连崩）：
    ① **错误归类成中文结论**。宿主（backend）只回传子进程 stderr 的尾巴，若把 ORT 原话
       （`CUDA failure 801` / `BFCArena::AllocateRawInternal` …）直接甩到界面，用户既看不懂
       又像天塌了。故先分 cuda / mem / other 三类，只说「显卡加速不可用」或「内存不足」
       这类能行动的话；**完整诊断落盘 output/logs/ort_cli_*.log** 供回传。
    ② **CUDA 失败自动回退 CPU**。便携包要能在「没有可用 NVIDIA/CUDA 环境」的机器上照常
       出谱（慢很多、且分离约需 4.5GB 内存），而不是当场弹框失败。健康机器仍走 CUDA 快路。
    ③ **剥掉 ANSI 转义**：ORM/CLI 的带色输出在界面里会渲染成 `[31m`、`Djm` 之类乱码。
    ④ **每次调用都写一条可读记录**（2026-11-01 四修）：判定理由、命令、结果、耗时、
       峰值内存、剥色后的输出、结论。成功也写 —— 否则「一首 90 秒」这种问题
       永远无法从日志回答（是显卡慢，还是根本走了处理器）。
    """
    global _CUDA_DEAD
    exe = resolve_ort_dll()
    # 🔴 引擎存在性检查（2026-10-25 补）：没有 AdofaiOrt.exe 时，subprocess.run 会直接抛
    #    `FileNotFoundError: [WinError 2] 系统找不到指定的文件`，堆栈指到 runtime\Lib\subprocess.py
    #    的 _winapi.CreateProcess —— 群友完全看不出是"运行时没下载"。这里改成能行动的中文提示。
    if not os.path.isfile(exe):
        _log_header()
        _log("")
        _log("!! 找不到推理引擎：%s" % exe)
        _log("   裁决 : 本程序不自带运行时，需要先下载（按显卡自动选 11.8 或 13）")
        raise RuntimeError(
            "推理引擎缺失：找不到 AdofaiOrt.exe\n"
            "  期望位置：%s\n"
            "  本程序不自带 CUDA/ORT 运行时。请先回到「环境检测」页点「下载运行时」\n"
            "  （页面会按你的显卡自动选 CUDA 11.8 或 13），下完再重新点开始。\n"
            "  若已下载过仍报此错，请把上面这行路径和程序目录截图反馈。\n"
            "  诊断日志：%s" % (exe, _log_path() or "（无法写入）"))
    # 自包含 .exe 直接执行；非自包含 .dll 才需要 dotnet 宿主
    if str(exe).lower().endswith(".exe"):
        base = [exe] + list(args)
    else:
        base = [DOTNET, exe] + list(args)

    env = None
    want_cuda = False
    exe_arch = arch_of_path(exe)
    is_sep = bool(args) and args[0] == "bsr-stft"      # 分离（吃显存） vs 转谱（很轻）
    force = bool(os.environ.get("ADOFAI_ORT_FORCE_CUDA"))

    # ── 决策：这次到底走显卡还是处理器，以及**为什么** ──────────────────────
    # 🔴 这段结论必须写进日志。2026-11-01 群友回传的日志里只有 ORT 英文，
    #    主人只能问「他是不是搞成 CPU 了」—— 而日志本身一个字都没说。
    decision = ""
    hint = ""
    if not ORT_CLI_CUDA:
        decision = "处理器 CPU（显卡加速被关掉了：ADOFAI_ORT_CLI_CUDA=0）"
    elif _CUDA_DEAD:
        decision = "处理器 CPU（本次运行里显卡已经失败过，不再重复尝试）"
    else:
        gpu_ok = _gpu_info()[0]
        cdirs = _cuda_bin_dirs()
        if not gpu_ok and not force:
            # 没有 N 卡/驱动：--cuda 必然在 provider 初始化（cudaGetDeviceCount）就挂，
            # 白等一轮还往界面刷一屏 ORT 英文（2026-10-31 群友日志）。直接走 CPU。
            decision = "处理器 CPU（没检测到可用的 NVIDIA 显卡/驱动）"
            sys.stderr.write("[ort_cli_shim] 未检测到 NVIDIA 显卡，直接走 CPU\n")
        elif not cdirs:
            # 找不到 CUDA 运行时 → 直接 CPU，避免 --cuda 触发但因缺 dll 而崩溃
            decision = "处理器 CPU（没找到这套运行时的 CUDA 运行库）"
            sys.stderr.write("[ort_cli_shim] 未找到 CUDA 运行时，直接走 CPU\n")
        elif not force and not sep_cc_ok(exe_arch):
            # 🔴 卡与**当前这套**运行时不匹配：CUDA 会一路走到 provider 里才报
            #    `cudaGetDeviceCount 801 / GPU=-1`（Pascal 装成 cuda13 就是这个死法，
            #    2026-11-01 两份群友日志），白等一轮还刷一屏英文。
            #    🔴 这条对转谱也生效：栈不匹配时任何 --cuda 都起不来，不只是分离。
            if sep_cc_ok_any():
                decision = ("处理器 CPU（装的是 %s，它要算力 %s，本机显卡只有 %s ⇒ 这套用不上；"
                            "换 %s 那套才能用显卡）"
                            % (exe_arch or "自带引擎", _cc_txt(min_cc_for(exe_arch)),
                               _cc_txt(gpu_cc()), wanted_arch()))
                hint = "换上 %s 之后：分离快 3~4 倍，内存还少占约 1.5GB" % wanted_arch()
                sys.stderr.write(
                    "[ort_cli_shim] 现在这套运行时要求算力 %s 起，本机显卡是 %s —— 本次直接走 CPU；"
                    "换成 CUDA 11.8 那套就能用显卡\n"
                    % (_cc_txt(min_cc_for(exe_arch)), _cc_txt(gpu_cc())))
            else:
                decision = ("处理器 CPU（本机显卡算力 %s，两套运行时最低都要 %s ⇒ 都用不上）"
                            % (_cc_txt(gpu_cc()), _cc_txt(MIN_SEP_CC)))
                sys.stderr.write(
                    "[ort_cli_shim] 显卡算力低于两套运行时的下限（%s），本次直接走 CPU\n"
                    % _cc_txt(MIN_SEP_CC))
        elif is_sep and not force and not sep_vram_ok():
            # 此刻空闲显存不够跑分离：直接走 CPU，省掉一轮注定失败的 CUDA 初始化
            # （OOM 后显存还不即时回收，越试越糟）。关掉占显存的程序后下一首就会走显卡。
            decision = ("处理器 CPU（此刻空闲显存 %dMB，分离要 %dMB）"
                        % (vram_free_mb(), MIN_SEP_FREE_MB))
            hint = "关掉浏览器/视频后，下一首就会走显卡"
            sys.stderr.write(
                "[ort_cli_shim] 空闲显存 %d MB 不够跑显卡分离（约需 %d MB），本首直接走 CPU；"
                "关掉浏览器/视频后可走显卡\n"
                % (vram_free_mb(), MIN_SEP_FREE_MB))
        else:
            want_cuda = True
            decision = ("显卡 GPU（%s，算力 %s，这套要 %s）"
                        % (_gpu_info()[1], _cc_txt(gpu_cc()), _cc_txt(min_cc_for(exe_arch))))
            # 注入对应栈的 CUDA/cuDNN 运行时到子进程 PATH（C# 进程需要这些 dll）
            cur = os.environ.get("PATH", "")
            env = dict(os.environ)
            env["PATH"] = ";".join(cdirs + [cur])

    tag = {"bsr-stft": "分离（BSR 分段推理）", "onsetnet": "转谱（OnsetNet）"}.get(
        args[0] if args else "", "推理")
    no = _log_call_start(tag, " ".join(os.path.basename(str(a)) for a in args), decision, hint)
    _log("命令     : " + " ".join(base + (["--cuda"] if want_cuda else [])))

    def _dec(b):
        return b.decode("utf-8", "replace") if b else ""

    def _tail(o, e, n=15):
        lines = [_clean(x) for x in (_dec(o) + "\n" + _dec(e)).splitlines() if x.strip()]
        return "\n".join(lines[-n:])

    def _verdict(txt):
        return {"mem": "内存不足（BFCArena 申请内存失败）—— 与显卡无关，是内存条不够",
                "cuda": "显卡/CUDA 初始化失败（这套运行时用不了这张卡，或驱动太旧）",
                "other": "其它错误"}[_classify(txt)]

    # 🔴 2026-11-01 三修（群友 GTX 1050 Ti）：已经决定走 CPU、而内存明显不够时，
    #    别再真跑一趟（实测 37 秒）再 OOM。他那份日志就是这么来的：等完一轮，
    #    最后只看到「内存不够」，完全不知道自己的卡换套运行时就能用显卡。
    #    留 600MB 余量，避免把「刚好够」的机器误判死。
    if is_sep and not want_cuda:
        _m_tot, _m_avail = _sys_mem_mb()
        if _m_avail > 0 and _m_avail < CPU_SEP_PEAK_MB - 600:
            _log("提前结束 : 可用内存 %dMB，处理器分离约需 %dMB ⇒ 不再真跑一遍（省几十秒白等）"
                 % (_m_avail, CPU_SEP_PEAK_MB))
            _log_call_end(no, 1, 0.0, 0.0, "", "", "内存不足（未实际运行，提前判定）")
            raise _fail("BFCArena::AllocateRawInternal Failed to allocate memory for requested buffer",
                        "", _arch_advice(), "\n完整日志：%s" % (_log_path() or "（无法写入）"))

    r = _spawn(base, want_cuda, env)
    fell_back = False
    if r.returncode != 0:
        first = _tail(r.stdout, r.stderr)
        _log_call_end(no, r.returncode, r.sec, r.peak_mb, _dec(r.stdout), _dec(r.stderr),
                      _verdict(first), kind="gpu" if want_cuda else "cpu")
        lf = _log_path()
        sys.stderr.write("[ort_cli_shim] CLI 失败 rc=%d (cuda=%s) 完整日志: %s\n"
                         % (r.returncode, want_cuda, lf or "（无法写日志）"))
        log_hint = ("\n完整日志：%s" % lf) if lf else ""
        if not want_cuda:
            # 🔴 事前就判「别用 CUDA」的那条路径也必须带建议：2026-11-01 群友的日志
            #    走的就是这里（算力不够 ⇒ 直接 CPU），结果内存不够时只看到「内存不够」，
            #    完全不知道「你的卡换 CUDA 11.8 那套就能用显卡、速度快还省内存」。
            raise _fail(first, "", _arch_advice(), log_hint)
        _CUDA_DEAD = True        # 后续调用别再试 CUDA，省掉每次的无效等待
        _log("")
        _log("回退     : 显卡这条路失败，改用处理器再跑一次")
        r2 = _spawn(base, False, env)
        # 🔴 回退那次的结果也必须留痕：2026-11-01 群友日志只有「801 失败」那一次，
        #    看不出回退 CPU 之后到底成没成（实际是内存不够），排查只能靠猜。
        _log("回退结果 : %s  rc=%d  耗时 %.1fs  峰值内存 %s"
             % ("成功" if r2.returncode == 0 else "失败", r2.returncode, r2.sec,
                ("%.0fMB" % r2.peak_mb) if r2.peak_mb > 0 else "未采到（进程太快）"))
        if r2.returncode == 0:
            # 🔴🔴 2026-11-01 六修：这里以前没有 return，回退成功后会继续往下走到
            #    末尾那句 `raise _fail(...)` ⇒ **明明处理器跑成功了，界面照样报「分离失败」**。
            #    症状极隐蔽：数据其实已经算出来、文件也写了，用户却看到失败；日志里也只剩
            #    「显卡 801」那一条，看不出后面其实成了。这正是「回退 CPU」这条保底
            #    从上线起就没真正生效的原因。
            sys.stderr.write("[ort_cli_shim] 本机显卡加速不可用，已自动切换 CPU 模式继续"
                             "（速度较慢，分离约需 %d MB 内存）\n" % CPU_SEP_PEAK_MB)
            r = r2
            fell_back = True
        else:
            _log_call_end(no, r2.returncode, r2.sec, r2.peak_mb, _dec(r2.stdout),
                          _dec(r2.stderr), _verdict(_tail(r2.stdout, r2.stderr)), kind="cpu")
            raise _fail(first, _tail(r2.stdout, r2.stderr), _arch_advice(), log_hint)

    _log_call_end(no, 0, r.sec, r.peak_mb, _dec(r.stdout), _dec(r.stderr),
                  ("成功：显卡没能起来，已自动改用处理器完成（慢 3~4 倍，结果一致）"
                   if fell_back else
                   "成功，走的是" + ("显卡" if want_cuda else "处理器（慢，但结果一致）")),
                  kind="cpu" if (fell_back or not want_cuda) else "gpu")

    # 调试回显（默认关）：ADOFAI_ORT_CLI_ECHO=1 时把 CLI 输出打到 stderr（已剥 ANSI），
    # 便于确认每步实际走的 EP（provider=CUDA/CPU）及 cudnn 加载情况。
    if os.environ.get("ADOFAI_ORT_CLI_ECHO", "").strip() in ("1", "true", "True"):
        if r.stdout:
            sys.stderr.write(_clean(_dec(r.stdout)))
        if r.stderr:
            sys.stderr.write(_clean(_dec(r.stderr)))
    return _dec(r.stdout)


class OrtCliShim:
    """onnxruntime.InferenceSession 的 drop-in 替身，把 run 转发到 C# CLI。"""

    def __init__(self, kind, model_path=None):
        self.kind = kind
        self.model_path = model_path

    def get_providers(self):
        return ["C#-CLI" + ("+CUDA" if ORT_CLI_CUDA else "-CPU")]

    def run(self, output_names, feed):
        if self.kind == "bsr":
            mix = np.ascontiguousarray(feed["mix"], dtype=np.float32)   # (1,2,N)
            mp = _tmp("mix"); sp = _tmp("stft")
            try:
                mix.reshape(-1).astype(np.float32).tofile(mp)
                _call(["bsr-stft", mp, sp, ORT_META])
                stft = np.fromfile(sp, dtype=np.float32)
            finally:
                _rm(mp); _rm(sp)     # 成功/失败都清，绝不留磁盘垃圾
            F = stft.size // (12 * 1025 * 2)
            return [stft.reshape(12, 1025, F, 2)]
        else:  # onset
            mel = np.ascontiguousarray(feed["mel"], dtype=np.float32)   # (1,6,128,T)
            mp = _tmp("mel"); sp = _tmp("logits")
            try:
                mel.reshape(-1).astype(np.float32).tofile(mp)
                _call(["onsetnet", mp, self.model_path, sp])
                logits = np.fromfile(sp, dtype=np.float32)                 # (T,)
            finally:
                _rm(mp); _rm(sp)
            return [logits.reshape(1, -1)]                             # (1,T) -> caller [0][0]=(T,)
