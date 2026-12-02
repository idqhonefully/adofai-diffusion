# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""bsr_mel.py — 训练端读取 BSR 7 通道 mel；没有缓存时**现场分离算一份**。

为什么改成现场算（2026-10-31）：
  以前这里只认预计算好的 .npy，缓存缺失就报错让用户去跑 precompute_bsr_mel.py。
  可那份脚本依赖 torch 版 BS-Roformer，分发包里根本没带 ⇒ 用户点「开始训练」必然
  撞报错，训练功能等于不可用。现在改成：缓存没有就当场分离（走包内出谱用的同一套
  ONNX 分离链路），算完顺手落盘，下次直接命中。
  · 分离 = `osn1_pipeline.bsr_separate`（ADOFAI_ORT_CLI=1 时外包给 AdofaiOrt.exe，
    Python 侧不需要 onnxruntime —— 训练运行时里也没有它）
  · 7 通道拼法 = `osn1_pipeline.build_7ch_mel`（与推理端逐字节同一份实现）

输出格式：(7,128,T) float32，通道顺序 [bass,drums,other,vocals,guitar,piano,full]
（与 osn1_pipeline.ONSET_CH7 / demucs_mel.STEMS 逐字节一致），
mel 前端 = librosa melspectrogram(hop=128)+log1p。
"""
from __future__ import annotations
import os
import sys
import hashlib
import numpy as np


N_MELS = 128
HOP_ONSET = 128
HOP_MS_ONSET = 1000.0 * HOP_ONSET / 22050.0   # ≈ 5.805 ms
# OnsetNet 7 通道语义顺序（与 osn1_pipeline.ONSET_CH7 一致）
STEMS = ["bass", "drums", "other", "vocals", "guitar", "piano", "full"]

BSR_CACHE_DIR = os.environ.get(
    "BSR_CACHE_DIR", r"D:\adofai-studio\audio-sep\bsr_train_cache")


def bsr_cache_path(audio_path, cache_dir=BSR_CACHE_DIR):
    """与 precompute_bsr_mel.bsr_cache_path 必须完全一致（同 key 才能命中）。"""
    try:
        st = os.stat(audio_path)
        h = hashlib.sha1(
            f"{os.path.abspath(audio_path)}|{st.st_size}|{st.st_mtime:.3f}|BSR7H128".encode()
        ).hexdigest()[:16]
        return os.path.join(cache_dir, h + ".npy")
    except Exception:
        return None


def _audioseq_root():
    """audio-sep 根（本文件在 training/ 下）。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def compute_mel7(audio_path):
    """现场分离 + 算 7 通道 mel，返回 (7,128,T) float32。

    用的就是出谱那条链路（BSR ONNX 分离 → build_7ch_mel），所以训练输入分布和
    推理时看到的完全同源。分离模型没下载时给一句人话，不抛堆栈。
    """
    root = _audioseq_root()
    for p in (root, os.path.join(root, "training")):
        if p not in sys.path:
            sys.path.insert(0, p)
    # 训练运行时里没有 python 版 onnxruntime，分离一律外包给 AdofaiOrt.exe
    os.environ.setdefault("ADOFAI_ORT_CLI", "1")

    try:
        import osn1_pipeline as P
        import osn1_stemjson as S
    except Exception as e:                       # 依赖不全时给出人话
        raise RuntimeError(
            "现场分离需要 audio-sep 的分离模块，但加载失败：%s" % e) from e

    onnx_path = P.DEFAULT_BSR_ONNX
    if not os.path.isfile(onnx_path):
        raise FileNotFoundError(
            "还没有分离模型，训练前需要先下载它（模型广场 → 分离模型）。\n"
            "  期望位置：%s" % onnx_path)

    # 原曲 22050 单声道（做 full 通道）+ 44100 立体声（喂分离）
    y_full22, _ = S._safe_load(audio_path, sr=P.SR, mono=True)
    y_full22 = np.asarray(y_full22, dtype=np.float32)
    y44, _ = S._safe_load(audio_path, sr=44100, mono=False)
    y44 = np.asarray(y44, dtype=np.float32)
    if y44.ndim == 1:
        y44 = np.stack([y44, y44], axis=0)
    if y44.shape[0] == 1:
        y44 = np.repeat(y44, 2, axis=0)

    stems44, n_run = P.bsr_separate(y44, P.get_bsr_session())
    print(f"[bsr] 分离完成（{n_run} 块）→ 拼 7 通道 mel", flush=True)
    global _COMPUTED
    _COMPUTED = True
    return np.asarray(P.build_7ch_mel(stems44, y_full22), dtype=np.float32)


def bsr_mel(audio_path, device=None, allow_compute=True):
    """返回 (7,128,T) float32。

    有缓存就直接读（逐位不变）；没有就现场分离算一份并落盘（allow_compute=False
    时退回旧行为：报错）。
    """
    cp = bsr_cache_path(audio_path)
    if cp and os.path.exists(cp):
        m = np.load(cp)
        if m.ndim == 3 and m.shape[0] == 7 and m.shape[1] == 128:
            return m.astype(np.float32)
        raise ValueError(f"BSR mel 缓存形状异常 {m.shape}: {cp}")

    if not allow_compute:
        raise FileNotFoundError(
            f"BSR mel 缓存缺失:\n  音频: {audio_path}\n  期望: {cp}")

    mel = compute_mel7(audio_path)
    if cp:
        try:
            os.makedirs(os.path.dirname(cp), exist_ok=True)
            np.save(cp, mel)                      # 下次直接命中，不再分离
        except OSError:
            pass                                  # 只读目录也别因此中断训练
    return mel



_COMPUTED = False


def release_sep():
    """分离会话放掉。

    走 C# CLI（ADOFAI_ORT_CLI=1）时每次分离都是一个跑完就退的 AdofaiOrt 进程，
    本来就不常驻；这里只兜「非 CLI 路径」留下的常驻会话，别让它和训练抢显存。
    没现场算过就什么都不做 —— 免得白白 import 一遍分离模块。
    """
    global _COMPUTED
    if not _COMPUTED:
        return None
    _COMPUTED = False
    try:
        import osn1_pipeline as P
        P._bsr_sess = None
    except Exception:
        pass
    try:
        import gc
        gc.collect()
    except Exception:
        pass
    return None

