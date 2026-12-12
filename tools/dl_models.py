# ADOFAI Diffusion | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-diffusion
# -*- coding: utf-8 -*-
"""dl_models.py —— ADOFAI Diffusion 模型 / 运行时下载器（绕开 403）。

为什么需要它：
    壳（C#）内置的下载器在部分版本里没给 HttpClient 设 User-Agent，而魔搭的
    LFS CDN（cdn-lfs-cn-1.modelscope.cn，Tengine）对**空 UA** 直接返回
    403 Forbidden。本脚本自己发请求、显式带 UA，因此不受影响。

它会做的事：
    1. 下载三个模型仓库到程序目录下的正确位置（已完整的文件自动跳过）
    2. （可选）下载并解压 ORT 运行时到 cuda13/ 或 cuda118/
       —— 自动按显卡型号判断；也可用 --arch cuda13 / cuda118 指定

用法（在程序根目录）：
    下载模型.bat                     # 只下模型
    下载模型.bat --runtime           # 模型 + 运行时
    下载模型.bat --runtime --arch cuda118
    下载模型.bat --check             # 只体检，不下载

断点续传：中断后重跑会从断点继续（按 .part 文件）。
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AdofaiDiffusion/1.0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BASE = "https://modelscope.cn/models/%s/resolve/%s/%s"

# ---- 与 HostApi.ModelRepos 保持一致的清单（改那边记得同步这里）----
MODELS = [
    ("iDQhonefully/adofai-osn1-onset", "e19af0b9934c91cadd61323e3177aa50dbe2fe05",
     "audio-sep/models/osn1",
     ["onset_net.onnx"]),
    ("iDQhonefully/adofai-bsroformer-sw", "0ec039d9e007cdc5bc8b4aee1ac5ec5b09d4d70e",
     "audio-sep/onnx_poc",
     ["_split_meta_g2.json"] + ["bsr_g2_s%02d.onnx" % i for i in range(14)]),
    ("iDQhonefully/adofai-muscriptor", "ac21c45b31d563d626a413f6f24e69c7670d48db",
     "audio-sep/models/muscriptor",
     sum([["%s/muscriptor_%s_%s.onnx" % (s, s, k) for k in ("conditioner", "prefill", "decode")]
          + ["%s/muscriptor_%s.weights.data" % (s, s), "%s/melfb.npz" % s]
          for s in ("small", "medium", "large")], [])),
]

RUNTIMES = {
    "cuda13": ("iDQhonefully/adofai-ort-cuda13", "bb9f068eec75950a2e3a9615737567f2161de253",
               ["onnxruntime-win-x64-cuda13.zip", "ort-extras-cuda13.zip"]),
    "cuda118": ("iDQhonefully/adofai-ort-cuda118", "e93e43ca65ad65e228365dd753a9a5209969f49e",
                ["onnxruntime-win-x64-cuda118.zip", "ort-extras-cuda118.zip"]),
}


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%d%s" % (n, u)) if u == "B" else ("%.1f%s" % (n, u))
        n /= 1024.0
    return str(n)


def open_url(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    return urllib.request.urlopen(req, timeout=120)


def remote_size(url: str) -> int | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            cr = r.headers.get("Content-Range") or ""
            m = re.search(r"/(\d+)$", cr)
            if m:
                return int(m.group(1))
            cl = r.headers.get("Content-Length")
            return int(cl) if cl else None
    except Exception:
        return None


def fetch_to(url: str, dest: str, label: str) -> bool:
    """带断点续传 + 进度。成功返回 True。"""
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    total = remote_size(url)
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if total is not None and have == total:
        os.replace(part, dest)
        print("  %-46s 已下载 ✓" % label)
        return True

    headers = {"User-Agent": UA, "Accept": "*/*"}
    if have:
        headers["Range"] = "bytes=%d-" % have
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            if have and r.status != 206:
                have = 0          # 服务端不支持续传，从头来
            mode = "ab" if have else "wb"
            t0 = time.time()
            got = have
            with open(part, mode) as fh:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    got += len(chunk)
                    if total:
                        pct = got * 100.0 / total
                        spd = (got - have) / max(time.time() - t0, 0.001)
                        sys.stdout.write("\r  %-40s %5.1f%%  %s / %s  %s/s   "
                                         % (label[:40], pct, human(got), human(total), human(spd)))
                        sys.stdout.flush()
        print()
        if total is not None and os.path.getsize(part) != total:
            print("  %-46s 大小不符（%d / %d），保留 .part 供续传"
                  % (label, os.path.getsize(part), total))
            return False
        os.replace(part, dest)
        return True
    except urllib.error.HTTPError as e:
        print("\n  %-46s HTTP %s %s" % (label, e.code, e.reason))
        return False
    except Exception as e:
        print("\n  %-46s 失败：%s" % (label, e))
        return False


def download_repo(repo: str, rev: str, rel_dir: str, files: list[str], check_only: bool) -> int:
    dst_dir = os.path.join(ROOT, rel_dir.replace("/", os.sep))
    print("\n[%s]  ->  %s" % (repo.split("/")[-1], rel_dir))
    ok = bad = skip = 0
    for fn in files:
        url = BASE % (repo, rev, "/".join(urllib.request.quote(p) for p in fn.split("/")))
        dest = os.path.join(dst_dir, fn.replace("/", os.sep))
        label = fn
        if os.path.exists(dest):
            rs = remote_size(url)
            ls = os.path.getsize(dest)
            if rs is None or rs == ls:
                print("  %-46s 已存在 ✓" % label)
                skip += 1
                continue
            print("  %-46s 大小不符（本地 %s / 云端 %s），重下" % (label, human(ls), human(rs)))
            try:
                os.remove(dest)
            except OSError:
                pass
        if check_only:
            rs = remote_size(url)
            print("  %-46s %s" % (label, "可下载 " + human(rs) if rs else "无法探测"))
            continue
        if fetch_to(url, dest, label):
            ok += 1
        else:
            bad += 1
    print("  小结：新下 %d，已有 %d，失败 %d" % (ok, skip, bad))
    return bad


def detect_arch() -> str:
    """Pascal 及更老（GTX 10/16 系）走 cuda118；其余默认 cuda13。"""
    name = ""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=15)
        name = (out.stdout or "").strip().splitlines()[0] if out.stdout.strip() else ""
    except Exception:
        pass
    if not name:
        return "cuda13"
    print("  检测到显卡：%s" % name)
    if re.search(r"GTX\s*(10|16)\d0|GTX\s*9\d0|Quadro\s*P\d|Tesla\s*P\d", name, re.I):
        return "cuda118"
    return "cuda13"


def download_runtime(arch: str, check_only: bool) -> int:
    repo, rev, zips = RUNTIMES[arch]
    dst_dir = os.path.join(ROOT, arch)
    print("\n[ORT 运行时 %s]  ->  %s" % (arch, arch))
    bad = 0
    for z in zips:
        url = BASE % (repo, rev, z)
        dest = os.path.join(dst_dir, z)
        if check_only:
            rs = remote_size(url)
            print("  %-46s %s" % (z, "可下载 " + human(rs) if rs else "无法探测"))
            continue
        if os.path.exists(dest) and remote_size(url) == os.path.getsize(dest):
            print("  %-46s 已存在 ✓" % z)
        elif not fetch_to(url, dest, z):
            bad += 1
            continue
        if not check_only:
            print("  解压 %s …" % z)
            try:
                with zipfile.ZipFile(dest) as zf:
                    zf.extractall(dst_dir)
            except Exception as e:
                print("  解压失败：%s" % e)
                bad += 1
    if not check_only and not bad:
        exe = os.path.join(dst_dir, "AdofaiOrt.exe")
        print("  %s" % ("就绪：" + exe if os.path.exists(exe) else "警告：解压后没找到 AdofaiOrt.exe"))
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description="ADOFAI Diffusion 模型/运行时下载器（带 UA，绕开 403）")
    ap.add_argument("--runtime", action="store_true", help="同时下载 ORT 运行时")
    ap.add_argument("--arch", choices=("cuda13", "cuda118"), default=None, help="运行时档位（默认按显卡自动判断）")
    ap.add_argument("--check", action="store_true", help="只体检，不下载")
    a = ap.parse_args()

    print("程序目录：%s" % ROOT)
    if not os.path.isdir(os.path.join(ROOT, "audio-sep")):
        print("\n[错误] 这个脚本要放在 ADOFAI Diffusion 的程序根目录里（与 启动.bat 同级）再运行。")
        return 2

    bad = 0
    for repo, rev, rel, files in MODELS:
        bad += download_repo(repo, rev, rel, files, a.check)

    if a.runtime:
        arch = a.arch or detect_arch()
        bad += download_runtime(arch, a.check)

    print("\n" + "=" * 64)
    if a.check:
        print("体检完毕（未下载任何文件）。")
    elif bad:
        print("有 %d 个文件没下成，重跑本脚本会接着下（断点续传）。" % bad)
    else:
        print("全部就绪，可以双击 启动.bat 了。")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断，重跑可续传。")
        sys.exit(130)
