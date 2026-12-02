"""julius resample_frac 的 numpy 复刻（零 torch）。

逐行对照 muscriptor.utils.resample（vendored julius，MIT）：
  gcd 约分 → sr = min(old,new)*rolloff → width = ceil(zeros*old/sr)
  idx = arange(-width, width+old)                      # taps = 2*width+old
  phase i (0..new-1):
      t = (-i/new + idx/old) * sr                      # f32 运算
      t = clamp(t, -zeros, zeros) * pi
      window = cos(t/zeros/2)**2                        # Hann 窗
      kernel = sinc(t)*window; kernel /= kernel.sum()   # 归一化保直流
  forward: replicate pad (width, width+old) → 与 kernel 做
      stride=old 的互相关（PyTorch conv1d 即互相关）→ 160 相位交织
      → 取前 floor(new*T/old) 个样本

与 torch 侧的差异仅在 conv 累加顺序（numpy 走 f64 matmul 求精确值），
相对误差 ~1e-7，远小于下游 STFT 已有的 1e-5 级舍入（实测通过 A/B）。
"""

import math

import numpy as np

_sinc_cache = {}


def _sinc_np(x):
    """sin(x)/x，x==0 处取 1（与 julius 的 torch.where 语义一致）。"""
    out = np.sin(x) / np.where(x == 0, np.float32(1.0), x)
    return np.where(x == 0, np.float32(1.0), out)


def build_kernel(old_sr, new_sr, zeros=24, rolloff=0.945):
    """返回 [new_sr, taps] f32 多相核（与 julius ResampleFrac.kernel 对齐）。"""
    key = (old_sr, new_sr, zeros, rolloff)
    if key in _sinc_cache:
        return _sinc_cache[key]
    gcd = math.gcd(int(old_sr), int(new_sr))
    old_sr_r, new_sr_r = old_sr // gcd, new_sr // gcd
    if old_sr_r == new_sr_r:
        _sinc_cache[key] = None
        return None
    sr = min(new_sr_r, old_sr_r) * rolloff
    width = math.ceil(zeros * old_sr_r / sr)
    idx = np.arange(-width, width + old_sr_r).astype(np.float32)
    kernels = np.empty((new_sr_r, idx.shape[0]), dtype=np.float32)
    z32 = np.float32(zeros)
    for i in range(new_sr_r):
        # 标量先在 f64 算再转 f32（torch Python scalar 语义），数组运算保持 f32
        t = (np.float32(-i / new_sr_r) + idx / np.float32(old_sr_r)) * np.float32(sr)
        t = np.clip(t, -z32, z32)
        t = t * np.float32(math.pi)
        window = np.cos(t / z32 / np.float32(2.0)) ** 2
        kernel = _sinc_np(t) * window
        kernel = kernel / np.float32(kernel.sum())
        kernels[i] = kernel
    _sinc_cache[key] = kernels
    return kernels


def resample_frac(wav, old_sr, new_sr, zeros=24, rolloff=0.945):
    """wav: [C, T] 或 [T] f32 → 重采样到 new_sr（默认 floored 输出长度）。"""
    wav = np.asarray(wav, dtype=np.float32)
    lead = wav.shape[:-1]
    x = wav.reshape(-1, wav.shape[-1])
    kernels = build_kernel(old_sr, new_sr, zeros, rolloff)
    if kernels is None:
        return wav
    gcd = math.gcd(int(old_sr), int(new_sr))
    old_r, new_r = old_sr // gcd, new_sr // gcd
    taps = kernels.shape[1]
    width = (taps - old_r) // 2
    assert 2 * width + old_r == taps
    xp = np.pad(x, ((0, 0), (width, width + old_r)), mode="edge")
    # 互相关帧视图：[L', taps]；out[j, i] = sum_k xp[j*old_r + k] * kernels[i, k]
    frames = np.lib.stride_tricks.sliding_window_view(xp, taps, axis=1)[:, ::old_r]
    out = (frames.astype(np.float64) @ kernels.T.astype(np.float64))
    out = out.astype(np.float32).reshape(-1)                    # 相位交织
    n_out = (new_r * x.shape[-1]) // old_r
    out = out[:n_out]
    return out.reshape(*lead, n_out)
