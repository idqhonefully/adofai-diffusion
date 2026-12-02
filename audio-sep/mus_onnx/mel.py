"""muscriptor log-mel 前端的 numpy 复刻（零 torch）。

参数与 muscriptor.modules.mel_spectrogram._MelSpectrogram 完全一致
（transcription_model._build_model 硬编码值）：
  sr=16000  n_fft=2048  hop=160(sr/100Hz)  n_mels=512  power=1.0
  center=True pad_mode='reflect'  htk mel  norm=None
log(mel + 1e-6) 由 ONNX conditioner 图内部完成（与 torch 侧同点位），
本模块只产出 power=1.0 的幅度 mel。

🔴 window/fb 一律从 checkpoint 的 safetensors 直读（运行期真实张量）：
公式重算的 fb 与 checkpoint 差 2.7e-4（float32 linspace/log10 舍入），
足以让 log 域误差炸到 6.7（2026-10-18 实测）。
🔴 FFT/matmul 走 float64 求精确值再转 f32：torch f32 pocketfft 的舍入
无法在 torch 之外复刻（实测 torch-f32 vs numpy-f64 mag 差 1.5e-5，
scipy-f32 pocketfft 同样差 2.3e-5——不同构建的 pocketfft/FMA 收缩不同），
取 f64 精确值是与 torch 偏差最小的可行路线。
"""

import os

import numpy as np

SR = 16000
N_FFT = 2048
HOP = 160            # SR / frame_rate(100)
N_MELS = 512
EPS = 1e-6
FRAME_RATE = 100

_FB_KEY = ("condition_provider.conditioners.self_wav"
           ".mel_spec_transform.mel_scale.fb")
_WIN_KEY = ("condition_provider.conditioners.self_wav"
            ".mel_spec_transform.spectrogram.window")

_cache = {}


def load_window_fb(model_dir):
    """读 window [2048] / fb [1025,512]（f32）。

    来源（按顺序，同目录优先，再回退共享目录）：
      1. <model_dir>/melfb.npz          —— 打包器产物（每档各一份，兼容旧布局）
      2. <model_dir>/../melfb.npz       —— 跨三档共享一份（🔴 正式包布局，省 ~4MB）
      3. <model_dir>/model.safetensors  —— 开发/未打包布局（已删，仅兜底）
    """
    key = os.path.abspath(model_dir)
    if key in _cache:
        return _cache[key]
    npz = os.path.join(model_dir, "melfb.npz")
    npz_shared = os.path.join(model_dir, "..", "melfb.npz")
    ckpt = os.path.join(model_dir, "model.safetensors")
    if os.path.isfile(npz):
        z = np.load(npz)
        win, fb = z["window"], z["fb"]
    elif os.path.isfile(npz_shared):
        z = np.load(npz_shared)
        win, fb = z["window"], z["fb"]
    elif os.path.isfile(ckpt):
        from mus_onnx.utils.safetensors import read_f32
        win = read_f32(ckpt, _WIN_KEY)
        fb = read_f32(ckpt, _FB_KEY)
    else:
        raise FileNotFoundError("window/fb 来源不存在：%s / %s / %s"
                               % (npz, npz_shared, ckpt))
    assert win.shape == (N_FFT,) and fb.shape == (N_FFT // 2 + 1, N_MELS), \
        (win.shape, fb.shape)
    _cache[key] = (win, fb)
    return _cache[key]


def wav_to_power_mel(wav, orig_sr=SR, window=None, fb=None):
    """wav: [T] 或 [C, T] float32。返回 power=1.0 幅度 mel [T_frames, 512]。

    window/fb 必须由 load_window_fb() 从 checkpoint 提供（否则报错——
    公式重算路线已被实测否决）。
    orig_sr != 16000 时用 resample_poly 重采样（sinc，与 julius 同族；
    链路约定 BSR 分轨 44.1k 在此入、16k 出）。
    """
    if window is None or fb is None:
        raise ValueError("window/fb must come from checkpoint "
                         "(load_window_fb); formula path is not bit-safe")
    wav = np.asarray(wav, dtype=np.float32)
    if wav.ndim == 2:
        wav = wav.mean(axis=0)
    if orig_sr != SR and orig_sr > 0:
        # 🔴 必须复刻 julius resample_frac（官方 load_audio 走它），不能用
        # scipy resample_poly——滤波器设计不同，44.1k 入口会产生设计级偏差。
        from mus_onnx.resample import resample_frac
        wav = resample_frac(wav, int(orig_sr), SR)
    # torch.stft(center=True, pad_mode='reflect')：两侧 reflect pad n_fft//2
    x = np.pad(wav.astype(np.float64), N_FFT // 2, mode="reflect")
    n_frames = 1 + (len(x) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n_frames)[:, None]
    frames = x[idx] * window.astype(np.float64)            # [T, 2048]
    spec = np.abs(np.fft.rfft(frames, axis=-1))            # [T, 1025] f64 精确值
    return (spec @ fb.astype(np.float64)).astype(np.float32)


def length_to_mask_np(actual_samples, max_frames):
    """对齐 muscriptor.utils.sampling.length_to_mask：arange(T) < ceil(len/hop)。"""
    n = int(np.ceil(actual_samples / float(HOP)))
    return (np.arange(max_frames) < n).astype(np.float32)
