# ADOFAI Diffusion | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-diffusion
# -*- coding: utf-8 -*-
"""bsr_sep_cli.py — BS-RoFormer-SW ONNX 分离 CLI（torch-free，to_midi 第 2 步专用）。

backend.to_midi 的第 2 步（BSR 分离）入口：
    job/input.wav  ->  stems_dir/input_<src>.wav  （6 源，含 vocals）

与 OSN1 主链共用同一条分离实现（osn1_pipeline.bsr_separate，同一 ONNX 模型、
同一条图分割链）：
  · venv 模式（开发树）    → 进程内 onnxruntime(CUDA)
  · runtime 模式（便携包） → ADOFAI_ORT_CLI=1，由 ort_cli_shim 外包给 AdofaiOrt.exe
不依赖 bs_roformer 包与 BS-Rofo-SW-Fixed.ckpt（2026-10-18 从 torch 老路切来）。

用法：python bsr_sep_cli.py --input <wav 或含 input.wav 的目录> --out <目录>
"""
import argparse
import os
import sys

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import osn1_pipeline as O  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="BS-RoFormer-SW ONNX 分离 6 轨")
    ap.add_argument("--input", required=True,
                    help="input.wav 路径，或包含 input.wav 的目录（兼容 BSR 老契约）")
    ap.add_argument("--out", required=True, help="分轨输出目录")
    args = ap.parse_args()

    inp = args.input
    if os.path.isdir(inp):
        inp = os.path.join(inp, "input.wav")
    if not os.path.isfile(inp):
        print("[bsr] 输入不存在：%s" % inp, flush=True)
        return 2
    os.makedirs(args.out, exist_ok=True)

    y, sr = sf.read(inp, dtype="float32", always_2d=True)   # (N, 2)
    if y.shape[1] == 1:
        y = np.repeat(y, 2, axis=1)
    y44 = np.ascontiguousarray(y.T)                          # (2, N)
    if sr != 44100:
        import librosa
        y44 = np.stack([librosa.resample(y44[c], orig_sr=sr,
                                         target_sr=44100)
                        for c in range(y44.shape[0])]).astype(np.float32)
        print("[bsr] 输入 %dHz → 重采样到 44100Hz" % sr, flush=True)

    stems, n_run = O.bsr_separate(y44)                       # dict{源名: 单声道@44100}
    for name in O.BSR_SRC:
        mono = stems.get(name)
        if mono is None:
            continue
        out = os.path.join(args.out, "input_%s.wav" % name)
        sf.write(out, np.asarray(mono, dtype=np.float32), 44100)
        print("[bsr] 写出 %s（%.1fs）"
              % (os.path.basename(out), len(mono) / 44100.0), flush=True)
    print("[bsr] 分轨完成：%d 源 → %s" % (len(stems), args.out), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
