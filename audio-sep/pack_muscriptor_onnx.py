"""MuScriptor ONNX 三图打包器：跨图去重 + 单一共享权重文件（低内存流式）。

背景：torch.onnx.export 的 prefill/decode 各带一套权重（small 2×406MB /
medium 2×1.2GB）；large（>2GB）导出器自动改外置数据（每 tensor 一个文件）。
三档全装远超 safetensors 总量，直接分发违反「磁盘不增大」铁律。

本脚本把每个 size 的 3 张图（conditioner/prefill/decode）的 initializer 按
**内容哈希**跨图去重，流式写出：
  muscriptor_<size>_{conditioner,prefill,decode}.onnx  瘦 protos（初始器改外置引用）
  muscriptor_<size>.weights.data                       唯一权重（≈safetensors 大小）
  ../melfb.npz                                         window+fb（跨三档共享一份，从 safetensors 拷）

内存策略：onnx.load(load_external_data=False) 只拿 protos；tensor 字节按
(file, offset, length) 直接从磁盘读，峰值内存与模型大小无关。

用法：
  python pack_muscriptor_onnx.py --size small --indir <导出目录> \
      --outdir <pkg> [--ckpt models/muscriptor/<size>/model.safetensors]
  python pack_muscriptor_onnx.py --size all ...
"""
import argparse
import hashlib
import os

import numpy as np
import onnx
from onnx import TensorProto

KINDS = ("conditioner", "prefill", "decode")


def _read_tensor_bytes(init, base_dir):
    """按 protobuf 里的 data_location 取字节（内嵌 raw_data 或外置文件）。"""
    if init.data_location == TensorProto.EXTERNAL:
        loc = off = ln = None
        for kv in init.external_data:
            if kv.key == "location":
                loc = kv.value
            elif kv.key == "offset":
                off = int(kv.value)
            elif kv.key == "length":
                ln = int(kv.value)
        if loc is None:
            raise ValueError("external_data 缺 location: %s" % init.name)
        path = loc if os.path.isabs(loc) else os.path.join(base_dir, loc)
        with open(path, "rb") as f:
            if off:
                f.seek(off)
            return f.read(ln) if ln else f.read()
    return bytes(init.raw_data)


def _redirect_tensor(t, base_dir, df, index, counters, data_name,
                    externalize_inline=True):
    """把一个 TensorProto（初始化器或 Constant 节点属性）的字节归集到共享权重文件，
    并把它的 external_data 重定向到共享文件（位置/偏移/长度）。

    externalize_inline=True  ：内联 raw_data 也外置（用于 initializer，跨图去重必需）。
    externalize_inline=False ：仅重定向 torch 已外置的张量，内联常量保持原样
                              （用于 Constant 节点属性——内联常量外置后
                               onnxruntime 在 shape inference 阶段读不出）。
    """
    if t.data_location == TensorProto.EXTERNAL:
        raw = _read_tensor_bytes(t, base_dir)
    elif t.HasField("raw_data") and len(t.raw_data) > 0:
        if not externalize_inline:
            return
        raw = bytes(t.raw_data)
    else:
        # 内联小常量（float_data 等）：保持原样，不外部化
        return
    h = hashlib.sha1(raw).digest()
    if h in index:
        off, ln = index[h]
        counters["dup"] += len(raw)
    else:
        off = df.tell()
        df.write(raw)
        ln = len(raw)
        index[h] = (off, ln)
        counters["uniq"] += ln
    t.ClearField("raw_data")
    t.data_location = TensorProto.EXTERNAL
    del t.external_data[:]
    for k, v in (("location", data_name), ("offset", str(off)),
                 ("length", str(ln))):
        e = t.external_data.add()
        e.key = k
        e.value = v
    counters["n"] += 1


def pack_size(size, indir, outdir, ckpt=None):
    os.makedirs(outdir, exist_ok=True)
    data_name = "muscriptor_%s.weights.data" % size
    data_path = os.path.join(outdir, data_name)
    index = {}          # sha1(bytes) -> (offset, length)
    counters = {"uniq": 0, "dup": 0, "n": 0}

    with open(data_path, "wb") as df:
        for kind in KINDS:
            src = os.path.join(indir, "muscriptor_%s_%s.onnx" % (size, kind))
            dst = os.path.join(outdir, "muscriptor_%s_%s.onnx" % (size, kind))
            print("[load] %s" % os.path.basename(src), flush=True)
            m = onnx.load(src, load_external_data=False)
            base = os.path.dirname(src)
            # 1) graph.initializer
            for init in m.graph.initializer:
                _redirect_tensor(init, base, df, index, counters, data_name)
            # 2) Constant 节点属性里的外部张量（large 模型导出器会把大常量写进节点属性，
            #    例如 Constant_XXXX_attr__value；这些不在 initializer 里，必须单独重定向）
            from onnx import AttributeProto
            for node in m.graph.node:
                if node.op_type != "Constant":
                    continue
                for attr in node.attribute:
                    if attr.name == "value" and attr.type == AttributeProto.TENSOR:
                        _redirect_tensor(attr.t, base, df, index, counters,
                                        data_name, externalize_inline=False)
            onnx.save(m, dst)
            print("[ok] %s（%d 初始器 + Constant 属性）" %
                  (os.path.basename(dst), len(m.graph.initializer)), flush=True)
            del m

    # window/fb → melfb.npz（safetensors 删除后的唯一来源）。
    # 🔴 跨三档共享一份（写到 outdir 上级），省 ~4MB；loader 会回退到 ../melfb.npz。
    if ckpt and os.path.isfile(ckpt):
        import json
        import struct
        with open(ckpt, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            hdr = json.loads(f.read(n).decode("utf-8"))
        base = 8 + n

        def rd(key, shape):
            a, b = hdr[key]["data_offsets"]
            with open(ckpt, "rb") as f:
                f.seek(base + a)
                return np.frombuffer(f.read(b - a), dtype="<f4").reshape(shape)

        shared = os.path.join(outdir, "..", "melfb.npz")
        os.makedirs(os.path.dirname(shared), exist_ok=True)
        np.savez(shared,
                 window=rd("condition_provider.conditioners.self_wav"
                           ".mel_spec_transform.spectrogram.window", (2048,)),
                 fb=rd("condition_provider.conditioners.self_wav"
                       ".mel_spec_transform.mel_scale.fb", (1025, 512)))
        print("[ok] melfb.npz (shared) -> %s" % shared, flush=True)

    print("[done] size=%s 张量=%d 唯一权重 %.1f MB，跨图去重省下 %.1f MB" %
          (size, counters["n"], counters["uniq"] / 1e6, counters["dup"] / 1e6))
    return data_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", required=True)
    ap.add_argument("--indir", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--ckpt-root", default=r"D:\adofai-diffusion_C\audio-sep\models\muscriptor")
    a = ap.parse_args()
    sizes = ("small", "medium", "large") if a.size == "all" else (a.size,)
    for s in sizes:
        ckpt = os.path.join(a.ckpt_root, s, "model.safetensors")
        pack_size(s, a.indir, a.outdir, ckpt=ckpt)


if __name__ == "__main__":
    main()
