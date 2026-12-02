# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""从 onset_net.onnx（云端原件）反推出 PyTorch state_dict，救回被覆盖的 .pt 权重。

为什么必须这么干：正式权重 `onset_net_bsr.pt` 在 2026-10-30 22:41 被一次试跑覆盖，
本地没有任何备份；但 `onset_net.onnx` 是**覆盖前**导出的、且与魔搭云端逐字节相同
（sha256 72f7e3df…），所以它就是那份权重的另一个容器。

映射不是猜的，全部来自 ONNX 图本身：
  - 卷积/GRU 的 W、R 直接用同名 initializer（图里由 Slice+Concat([gate1,gate0,gate2])
    转成 ONNX 的 z,r,h 门序，说明 initializer 存的是 PyTorch 原生 (r,z,n) 序）。
  - GRU 的偏置在图上作为一个 (2, 6H) 的 initializer 喂进 GRU 节点（linear_before_reset=1），
    布局是 [Wb(zrh), Rb(zrh)]，要按 ONNX 门序拆开再转回 PyTorch 的 (r,z,n)。
  - 输出头是 `permute_1`(256,1) + `head_b`，对应 head.weight.T / head.bias。

三重校验：
  ① 14 个同名张量与 ONNX 逐位相同（直接赋值，天然成立，打印确认）；
  ② 与"被污染"的那份 .pt 逐张量比：应当只有 1e-3~3e-2 的漂移（43 步 Adam 的量级）。
     如果门序映射搞错了，这里会看到 0.1~0.3 的差，一眼就能发现。
  ③ 让 onnx 的 ReferenceEvaluator（纯 numpy 后端）真跑这张图，与 PyTorch 模型输出对拍，
     要求 < 1e-5。这一步才是"还原出来的 .pt 就是云端那个模型"的硬证据。

用法：
  mus_env/Scripts/python.exe restore_pt_from_onnx.py            # 只校验，不写文件
  mus_env/Scripts/python.exe restore_pt_from_onnx.py --write    # 校验通过后写回 .pt
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import onnx
import torch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                      # = audio-sep/
OSN = ROOT / "models" / "osn1"
ONNX_PATH = OSN / "onset_net.onnx"
PT_PATH = OSN / "onset_net_bsr.pt"
PT_DAMAGED = OSN / "onset_net_bsr.pt.damaged_20261030"

sys.path.insert(0, str(ROOT / "training"))
from onset_net import OnsetNet, normalize_mel      # noqa: E402

HID = 128
SAME_NAMED = [
    "conv.0.weight", "conv.0.bias", "conv.2.weight", "conv.2.bias",
    "conv.4.weight", "conv.4.bias",
    "gru.weight_ih_l0", "gru.weight_hh_l0",
    "gru.weight_ih_l0_reverse", "gru.weight_hh_l0_reverse",
    "gru.weight_ih_l1", "gru.weight_hh_l1",
    "gru.weight_ih_l1_reverse", "gru.weight_hh_l1_reverse",
]


def zrh_to_rzn(v: np.ndarray) -> np.ndarray:
    """ONNX 的 (z,r,h) 门序 -> PyTorch 的 (r,z,n) 门序。"""
    z, r, n = v[:HID], v[HID:2 * HID], v[2 * HID:3 * HID]
    return np.concatenate([r, z, n], axis=0)


def build_state_dict(init: dict, graph) -> dict:
    sd = {k: torch.from_numpy(np.ascontiguousarray(init[k])) for k in SAME_NAMED}

    gru_nodes = [n for n in graph.node if n.op_type == "GRU"]
    assert len(gru_nodes) == 2, f"GRU 节点数 {len(gru_nodes)} != 2"
    for layer, node in enumerate(gru_nodes):
        B = init[node.input[3]]                     # (2, 6H) = [Wb(zrh) | Rb(zrh)]
        assert B.shape == (2, 6 * HID), f"GRU 偏置形状异常 {B.shape}"
        for di, suf in ((0, ""), (1, "_reverse")):
            wb, rb = B[di][:3 * HID], B[di][3 * HID:]
            sd[f"gru.bias_ih_l{layer}{suf}"] = torch.from_numpy(zrh_to_rzn(wb))
            sd[f"gru.bias_hh_l{layer}{suf}"] = torch.from_numpy(zrh_to_rzn(rb))

    sd["head.weight"] = torch.from_numpy(np.ascontiguousarray(init["permute_1"].T))
    sd["head.bias"] = torch.from_numpy(np.ascontiguousarray(init["head_b"]))
    return sd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="校验通过后写回 .pt")
    a = ap.parse_args()

    m = onnx.load(str(ONNX_PATH))
    init = {i.name: onnx.numpy_helper.to_array(i) for i in m.graph.initializer}
    sd = build_state_dict(init, m.graph)

    print(f"[1/3] 从 {ONNX_PATH.name} 还原 {len(sd)} 个张量")
    model = OnsetNet(n_mels=128, hidden=HID, freq_ch=64, in_channels=7)
    missing, unexpected = model.load_state_dict(sd, strict=True), None
    print(f"      load_state_dict(strict=True) 通过；参数量 {sum(p.numel() for p in model.parameters()):,}")

    # ---- 校验②：与被污染的那份比，只应有训练漂移 ----
    print(f"\n[2/3] 与被覆盖的旧文件对照（{PT_DAMAGED.name}）")
    if PT_DAMAGED.is_file():
        dmg = torch.load(str(PT_DAMAGED), map_location="cpu")
        worst = 0.0
        for k in sd:
            d = float((sd[k] - dmg[k]).abs().max())
            worst = max(worst, d)
            print(f"      {k:28s} 最大差 {d:.4e}   尺度 {float(dmg[k].abs().mean()):.4f}")
        print(f"      => 全张量最大差 {worst:.4e}（映射错了会是 0.1~0.3，不会这么小）")
    else:
        print("      （没有对照文件，跳过）")

    # ---- 校验③：让 onnx 自己跑这张图（ReferenceEvaluator，纯 numpy 后端），与 PyTorch 模型对拍 ----
    print("\n[3/3] 独立前向对拍（ONNX 参考执行器 vs torch）")
    torch.manual_seed(0)
    x = torch.randn(1, 7, 128, 200, dtype=torch.float32)

    model_d = OnsetNet(n_mels=128, hidden=HID, freq_ch=64, in_channels=7).double()
    model_d.load_state_dict({k: v.double() for k, v in sd.items()})
    model_d.eval()
    with torch.no_grad():
        # 图里自带逐样本标准化，所以 torch 侧先走 normalize_mel 再喂模型，两边口径才一致
        y_t = model_d(normalize_mel(x.double()))[0].numpy()

    from onnx.reference import ReferenceEvaluator
    y_ref = ReferenceEvaluator(m).run(None, {"mel": x.numpy()})[0]
    y_ref = np.asarray(y_ref).reshape(-1)

    d = float(np.abs(y_ref - y_t).max())
    print(f"      torch 输出范围 [{y_t.min():.4f}, {y_t.max():.4f}]  点数 {y_t.size}")
    print(f"      onnx  输出范围 [{y_ref.min():.4f}, {y_ref.max():.4f}]  点数 {y_ref.size}")
    print(f"      最大绝对差 = {d:.3e}  ->  {'通过 ✅' if d < 1e-5 else '不通过 ❌'}")

    ok = d < 1e-5
    if not ok:
        print("\n映射没对上，不写文件。")
        return 1

    if a.write:
        torch.save({k: v.float() for k, v in sd.items()}, str(PT_PATH))
        print(f"\n[写入] {PT_PATH}  {PT_PATH.stat().st_size} 字节")
        # 顺带把 best 也还原成同一份：事故里它和 .pt 是同一批被覆盖的
        best = OSN / "onset_net_bsr.best.pt"
        torch.save({k: v.float() for k, v in sd.items()}, str(best))
        print(f"[写入] {best}  {best.stat().st_size} 字节")
    else:
        print("\n（未加 --write，只校验不写盘）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
