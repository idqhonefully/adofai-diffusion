# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""dataset_locator.py — 训练集 / 特征缓存在哪，只在这一处判定。

两个使用方必须看到同一份答案，否则界面说"找到了"、训练却报"没数据"：
  · 训练脚本 `training/train_onset_bsr.py`（真正读数据的那个）
  · 壳的「训练」页体检（`HostApi.TrainInfo`，通过本模块命令行取答案）

⚠ 本模块**不 import torch / numpy**，可以被冷启动地跑（壳每次打开训练页都会问一次）。

命令行（体检用）：
    python -c "import dataset_locator as d; print(d.resolve()); print(d.count())"
      → 第 1 行 = 数据目录（os.pathsep 分隔，可多个）
      → 第 2 行 = "配对/音频/谱面"
      → 第 3 行 = 特征缓存目录
      → 第 4 行 = 缓存里有多少首（.npy 个数）
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # audio-sep/training/
AUDIO_SEP = HERE.parent                          # audio-sep/

#: 特征缓存位置覆盖文件（一行，写死一个目录）。用于"缓存放在别的树/别的盘"的场景：
#: 28 GB 的 BSR 7 通道特征不可能随包分发，也没必要为每棵树复制一份。
CACHE_POINTER = AUDIO_SEP / "bsr_cache_dir.txt"

#: 候选数据根（每首一个子文件夹：音频 + .adofai）。按顺序取第一个存在的组合。
#: 本机既有训练集放在 last_bak 里，是历史事实，列在这里而不是散落到各处。
DATASET_GROUPS = (
    ("包内数据集", [AUDIO_SEP / "dataset" / "melody", AUDIO_SEP / "dataset" / "vocal"]),
    ("包内 train_single", [AUDIO_SEP / "train_single" / "melody", AUDIO_SEP / "train_single" / "vocal"]),
    ("本机既有训练集", [Path(r"D:\last_bak\adofai_diffusion_before_setspeed\train_single\melody"),
                       Path(r"D:\last_bak\adofai_diffusion_before_setspeed\train_single\vocal")]),
)

AUDIO_EXT = (".ogg", ".mp3", ".wav", ".flac", ".m4a")
CHART_EXT = (".adofai",)


def resolve() -> str:
    """返回 `os.pathsep` 连接的数据目录串。环境变量 `ADOFAI_TRAIN_DIR` 优先。"""
    env = os.environ.get("ADOFAI_TRAIN_DIR")
    if env:
        return env
    for _name, dirs in DATASET_GROUPS:
        alive = [str(d) for d in dirs if d.is_dir()]
        if alive:
            return os.pathsep.join(alive)
    return os.pathsep.join(str(d) for d in DATASET_GROUPS[0][1])


def _dirs(train_dir: str | None = None) -> list[str]:
    raw = train_dir if train_dir is not None else resolve()
    if isinstance(raw, (list, tuple)):
        return [str(d) for d in raw]
    return [d for d in str(raw).split(os.pathsep) if d]


def count(train_dir: str | None = None) -> tuple[int, int, int]:
    """(配对数, 音频数, 谱面数)。配对 = 同一子文件夹里既有音频又有谱面。"""
    pairs = n_audio = n_chart = 0
    for root in _dirs(train_dir):
        if not os.path.isdir(root):
            continue
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            sub = os.path.join(root, name)
            if not os.path.isdir(sub):
                continue
            try:
                files = os.listdir(sub)
            except OSError:
                continue
            has_a = any(f.lower().endswith(AUDIO_EXT) for f in files)
            has_c = any(f.lower().endswith(CHART_EXT) for f in files)
            n_audio += has_a
            n_chart += has_c
            pairs += has_a and has_c
    return pairs, n_audio, n_chart


def resolve_cache() -> str:
    """特征缓存目录（BSR 7 通道 mel 的 .npy）。顺序：

    1) 环境变量 `BSR_CACHE_DIR`
    2) 本树的 `audio-sep/bsr_train_cache`（里面有 .npy 才算）
    3) `audio-sep/bsr_cache_dir.txt` 里写的路径（给"缓存放在别的树"用的显式指针）

    按"有货才认"判定：空目录不算命中，否则界面会显示 0 首却把训练引到一个空目录。
    """
    env = os.environ.get("BSR_CACHE_DIR")
    if env:
        return env
    local = AUDIO_SEP / "bsr_train_cache"
    if cache_count(local) > 0:
        return str(local)
    try:
        if CACHE_POINTER.is_file():
            p = CACHE_POINTER.read_text(encoding="utf-8").strip().strip('"')
            if p and cache_count(p) > 0:
                return p
    except OSError:
        pass
    return str(local)


def cache_count(cache_dir: str | os.PathLike | None = None) -> int:
    d = str(cache_dir) if cache_dir is not None else resolve_cache()
    try:
        return sum(1 for f in os.scandir(d) if f.name.endswith(".npy") and f.is_file())
    except OSError:
        return 0


if __name__ == "__main__":
    print(resolve())
    print("%d/%d/%d" % count())
    print(resolve_cache())
    print(cache_count())
    sys.exit(0)
