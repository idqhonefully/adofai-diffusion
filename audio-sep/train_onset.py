# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""train_onset.py — 界面「训练」页的入口（采点模型 OSN1 的重训/微调）。

壳（C#）找的就是这个路径：`<包根>/audio-sep/train_onset.py`。
真正的训练逻辑在 `training/train_onset_bsr.py`（从 last_bak 原脚本搬来，逐字未改，
只改了路径默认值），本文件只负责三件事：

  1) 把 `audio-sep/training` 挂进 sys.path（那些模块是平铺 import 的）；
  2) 把 BSR mel 缓存目录指到本工程的 `audio-sep/bsr_train_cache`
     —— 必须在 import 之前设，因为 `bsr_mel` 在 import 期就定下了这个常量；
  3) 原样把命令行参数转交给训练脚本（`runpy` → `__main__`）。

为什么用 runpy 而不是 import：训练脚本是"命令行程序"（argparse + `__main__` 里跑），
保持它零改动比改成函数更省事，以后跟上游对齐也只需要比那几处路径默认值。

解释器：`audio-sep/mus_env/Scripts/python.exe`（全工程唯一带 CUDA torch 的那份；
`runtime/python.exe` 只有 CPU 版 torch，训不动）。

例：
    audio-sep/mus_env/Scripts/python.exe audio-sep/train_onset.py --epochs 60
    audio-sep/mus_env/Scripts/python.exe audio-sep/train_onset.py --limit 8 --epochs 1   # 冒烟
"""
from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # = audio-sep/
TRAIN_DIR = HERE / "training"
ENTRY = TRAIN_DIR / "train_onset_bsr.py"

for p in (str(TRAIN_DIR), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

# 特征缓存位置：由 training/dataset_locator.py 统一判定（本树 → 指针文件 → 环境变量）。
# 必须在 runpy 之前设好：bsr_mel 在 import 期就把这个常量定死了。
if not os.environ.get("BSR_CACHE_DIR"):
    try:
        from dataset_locator import resolve_cache
        os.environ["BSR_CACHE_DIR"] = resolve_cache()
    except Exception:      # 判定失败就让下游按默认来，别把训练挡在门外
        pass

if __name__ == "__main__":
    if not ENTRY.is_file():
        print(f"[err] 训练脚本缺失：{ENTRY}", flush=True)
        raise SystemExit(2)
    runpy.run_path(str(ENTRY), run_name="__main__")
