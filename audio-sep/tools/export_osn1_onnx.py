# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""export_osn1_onnx.py —— 把训练好的 OnsetNet 权重（.pt）导成推理用的 ONNX。

为什么需要它：
    界面训练产出的是 `.pt`，而**生成谱面时读的是 `onset_net.onnx`**。
    中间这一步不做，练出来的模型对出谱零影响（文件在那儿躺着而已）。

它做的事（按顺序）：
    ① 读 `.pt`（兼容 {"state_dict": ...} 包装、兼容 .run.pt / .run.best.pt）
    ② 导出 ONNX：输入名 `mel`、输出名 `logits`、T 动态，和现网那份完全同一契约
    ③ 清掉多余的 value_info（体积/兼容都更干净）
    ④ IR 钳到 ≤9 —— 🔴 Pascal 那套 cuda118 栈的 ORT 1.16.3 只认到 IR 9
    ⑤ 自检一：ONNX 参考执行器 vs PyTorch 输出对拍（要求 max|Δ| < 1e-4）
    ⑥ 自检二：和现网 `onset_net.onnx` 比输出对拍（说明这次导出到底改没改行为）

安全边界：
    **默认绝不覆盖 `onset_net.onnx`**，产物落 `onset_net.exported.onnx`。
    真要替换必须显式 `--overwrite`，且会先按时间戳把旧文件备份一份。

用法（在 audio-sep 目录）：
    ./mus_env/Scripts/python.exe tools/export_osn1_onnx.py                 # 导正式权重
    ./mus_env/Scripts/python.exe tools/export_osn1_onnx.py --weights models/osn1/onset_net_bsr.run.best.pt
    ./mus_env/Scripts/python.exe tools/export_osn1_onnx.py --overwrite     # 确认无误后才替换
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # audio-sep/tools
ROOT = HERE.parent                              # audio-sep
TRAIN_DIR = ROOT / "training"                   # onset_net.py 在这儿
if str(TRAIN_DIR) not in sys.path:
    sys.path.insert(0, str(TRAIN_DIR))

OSN1_DIR = ROOT / "models" / "osn1"
IR_LIMIT = 9            # 🔴 cuda118 栈 ORT 1.16.3 的上限，见铁律 O
OPSET = 18
IN_CHANNELS = 7         # BSR 7 通道 mel


def _load_state_dict(path: Path):
    """读权重。兼容裸 state_dict 与 {"state_dict": ...} 两种存法。"""
    import torch
    obj = torch.load(str(path), map_location="cpu")
    if isinstance(obj, dict) and "state_dict" in obj and isinstance(obj["state_dict"], dict):
        obj = obj["state_dict"]
    if not isinstance(obj, dict):
        raise SystemExit(f"[err] {path} 里不是 state_dict（读到 {type(obj)}）")
    return {k: v for k, v in obj.items() if hasattr(v, "shape")}


def _build_model(sd):
    import torch
    from onset_net import OnsetNet

    # 通道数从权重形状读，比信任默认值可靠
    w = sd.get("conv.0.weight")
    if w is None:
        raise SystemExit("[err] 权重里找不到 conv.0.weight，这不像是 OnsetNet 的 state_dict")
    in_ch = int(w.shape[1])
    n_mels = int(w.shape[2])            # 卷积核在频率维的大小是 3，这里只做兜底
    net = OnsetNet(n_mels=128, in_channels=in_ch)
    net.load_state_dict(sd, strict=True)
    net.eval()
    n_par = sum(p.numel() for p in net.parameters())
    return net, in_ch, n_par


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--weights", default=str(OSN1_DIR / "onset_net_bsr.pt"),
                    help="训练产物（.pt）。默认取 warm-start 起点，试模型时指到 .run.best.pt")
    ap.add_argument("--out", default="", help="输出路径，默认 models/osn1/onset_net.exported.onnx")
    ap.add_argument("--opset", type=int, default=OPSET)
    ap.add_argument("--overwrite", action="store_true",
                    help="直接用导出结果替换 onset_net.onnx（会先按时间戳备份旧的）")
    ap.add_argument("--compare-to", default=str(OSN1_DIR / "onset_net.onnx"),
                    help="对比用的现网模型；不存在就跳过这项自检")
    ap.add_argument("--skip-check", action="store_true", help="跳过对拍（不建议）")
    a = ap.parse_args()

    import numpy as np
    import torch
    from onset_net import normalize_mel

    wp = Path(a.weights)
    if not wp.is_file():
        raise SystemExit(f"[err] 权重不存在：{wp}")
    out = Path(a.out) if a.out else (OSN1_DIR / "onset_net.exported.onnx")

    print(f"[in]  {wp}  ({wp.stat().st_size/1024/1024:.2f} MB)")
    sd = _load_state_dict(wp)
    net, in_ch, n_par = _build_model(sd)
    print(f"[net] in_channels={in_ch}  参数={n_par:,}")

    # 导出用的包装：
    #   ① 把逐样本标准化画进图里（推理端直接喂原始 log-mel，和现网那份契约一致）
    #   ② 🔴 把 `AdaptiveAvgPool2d((1, None))` 换成等价的 `mean(dim=2, keepdim=True)`。
    #      传统导出器（torchscript）不支持该层的动态输出尺寸，会直接抛错；
    #      两者在数学上完全等价：(B,C,1,T) 每个位置就是 128 个频率值的平均。
    #      等价性由下面的 check1 对拍原模型 forward 来证明，不靠嘴说。
    class Wrap(torch.nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m

        def forward(self, mel):
            h = self.m.conv[0](normalize_mel(mel))
            h = self.m.conv[1](h)
            h = self.m.conv[2](h)
            h = self.m.conv[3](h)
            h = self.m.conv[4](h)
            h = self.m.conv[5](h)
            h = h.mean(dim=2, keepdim=True)          # 等价 AdaptiveAvgPool2d((1, None))
            h = h.squeeze(2).permute(0, 2, 1)        # (B, T, freq_ch)
            out, _ = self.m.gru(h)
            return self.m.head(out).squeeze(-1)      # (B, T)

    wrap = Wrap(net).eval()
    dummy = torch.randn(1, in_ch, 128, 200, dtype=torch.float32)
    t0 = time.time()
    with torch.no_grad():
        torch.onnx.export(
            wrap, dummy, str(out),
            input_names=["mel"], output_names=["logits"],
            dynamic_axes={"mel": {3: "T"}, "logits": {1: "T"}},
            opset_version=a.opset,
            do_constant_folding=True,
            # 老版本 torch 用 dynamic_axes 就够；新版本再传 dynamo=False 走传统导出器
            **({"dynamo": False} if "dynamo" in torch.onnx.export.__code__.co_varnames else {}),
        )
    print(f"[export] 完成 {time.time()-t0:.1f}s -> {out}  ({out.stat().st_size/1024/1024:.2f} MB)")

    # ---- ③ 清 value_info + ④ 钳 IR ----
    import onnx
    m = onnx.load(str(out))
    n_vi = len(m.graph.value_info)
    del m.graph.value_info[:]
    ir_before = m.ir_version
    if m.ir_version > IR_LIMIT:
        m.ir_version = IR_LIMIT
    onnx.save(m, str(out))
    print(f"[clean] 清掉 value_info {n_vi} 条；IR {ir_before} -> {m.ir_version}"
          + ("（已钳到 ≤9）" if ir_before > IR_LIMIT else "（本来就不超）"))
    print(f"[graph] opset={[(o.domain or 'ai.onnx', o.version) for o in m.opset_import]}  "
          f"输入={[(i.name, [d.dim_param or d.dim_value for d in i.type.tensor_type.shape.dim]) for i in m.graph.input]}  "
          f"输出={[(o.name, [d.dim_param or d.dim_value for d in o.type.tensor_type.shape.dim]) for o in m.graph.output]}")

    if a.skip_check:
        print("[check] 已跳过（--skip-check）")
        return

    # ---- ⑤ 自检一：先证明「导出用的等价路径」= 原模型 forward，再证明 ONNX = 该路径 ----
    from onnx.reference import ReferenceEvaluator

    torch.manual_seed(1234)
    worst_eq, worst_onnx = 0.0, 0.0
    with torch.no_grad():
        for T in (1, 57, 400):
            x = torch.randn(1, in_ch, 128, T)
            y_net = net(normalize_mel(x))            # 真实 forward（含 AdaptiveAvgPool2d）
            y_wrap = wrap(x)                         # 导出用的等价写法
            y_o = np.asarray(ReferenceEvaluator(m).run(None, {"mel": x.numpy()})[0])
            d_eq = float((y_net - y_wrap).abs().max())
            d_on = float(np.abs(y_wrap.numpy() - y_o).max())
            worst_eq = max(worst_eq, d_eq)
            worst_onnx = max(worst_onnx, d_on)
            print(f"[check1] T={T:<4d} 等价写法 vs 原模型 max|Δ|={d_eq:.3e} | ONNX vs 等价写法 max|Δ|={d_on:.3e}")
    # 阈值说明：mean 与 AdaptiveAvgPool2d 数学等价，但 float32 下的累加顺序不同，
    # 差个几 e-6 是舍入，不是行为变化（ONNX 那侧同样量级）。真出问题会是 1e-1 以上。
    ok1 = worst_eq < 1e-5
    ok2 = worst_onnx < 1e-4
    print(f"[check1] 等价改写 {'通过 ✅' if ok1 else '不通过 ❌'}（{worst_eq:.3e}）"
          f" / ONNX 对拍 {'通过 ✅' if ok2 else '不通过 ❌'}（{worst_onnx:.3e}，fp32 舍入量级）")
    if not (ok1 and ok2):
        raise SystemExit("[err] 自检没过，不往下走（这个 ONNX 不可信）")

    # ---- ⑥ 自检二：与现网模型比输出 ----
    cp = Path(a.compare_to)
    if a.skip_check or not cp.is_file():
        print("[check2] 跳过（没有现网模型可对比）")
    else:
        m2 = onnx.load(str(cp))
        ev2 = ReferenceEvaluator(m2)
        torch.manual_seed(7)
        x = torch.randn(1, in_ch, 128, 400)
        y_new = np.asarray(ReferenceEvaluator(m).run(None, {"mel": x.numpy()})[0]).reshape(-1)
        y_old = np.asarray(ev2.run(None, {"mel": x.numpy()})[0]).reshape(-1)
        d = float(np.abs(y_new - y_old).max())
        rel = float(np.abs(y_new - y_old).mean() / max(1e-9, np.abs(y_old).mean()))
        print(f"[check2] 导出模型 vs 现网 {cp.name}: max|Δ|={d:.3e}  相对均值差={rel:.2%}"
              f"  -> {'权重同源（行为一致）' if d < 1e-4 else '行为已变（新模型）'}")

    # ---- 替换（默认不做）----
    target = OSN1_DIR / "onset_net.onnx"
    if a.overwrite:
        if target.is_file():
            bak = target.with_name(target.name + ".bak_" + time.strftime("%m%d_%H%M%S"))
            shutil.copy2(target, bak)
            print(f"[backup] {target.name} -> {bak.name}")
        shutil.copy2(out, target)
        print(f"[done] 已替换 {target}（{target.stat().st_size/1024/1024:.2f} MB）")
        print("       ⚠ C 树/精简包要一起同步，否则别人的还是旧模型。")
    else:
        print(f"[done] 产物留在 {out.name}，**没有动** {target.name}")
        print("       确认效果好，再带 --overwrite 跑一次；或手动 copy 过去。")


if __name__ == "__main__":
    main()
