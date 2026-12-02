"""最小 safetensors 读取器（零依赖，只读 F32/F16/BF16 标量张量）。

muscriptor checkpoint 里的 window/fb 是运行期真实使用的张量
（`_MelSpectrogram` 的 register_buffer），直接从 checkpoint 取可避开
「公式重算 vs float32 舍入」的差异（实测公式重算 fb 差 2.7e-4）。
"""

import json
import struct

import numpy as np

_DT = {
    "F32": ("<f4", np.float32),
    "F16": ("<f2", np.float16),
    "F64": ("<f8", np.float64),
    "I64": ("<i8", np.int64),
    "I32": ("<i4", np.int32),
}


def read_tensor(path, key):
    """返回 (ndarray, dtype_str)。只读目标张量，不解析整个文件。"""
    with open(path, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        hdr = json.loads(f.read(n).decode("utf-8"))
        if key not in hdr:
            raise KeyError("tensor %r not in %s" % (key, path))
        info = hdr[key]
        dt = info["dtype"]
        if dt not in _DT:
            raise ValueError("unsupported dtype %s" % dt)
        a, b = info["data_offsets"]
        f.seek(8 + n + a)
        raw = f.read(b - a)
    code, npdt = _DT[dt]
    arr = np.frombuffer(raw, dtype=np.dtype(code)).reshape(info["shape"])
    return arr, dt


def read_f32(path, key):
    arr, _ = read_tensor(path, key)
    return np.ascontiguousarray(arr, dtype=np.float32)
