"""导出 MuScriptor 三档 ONNX 推理图（conditioner / prefill / decode，带 KV cache）。

跑在 mus_env（torch 2.5.0+cu124，CPU 导出 fp32）：
    python export_muscriptor_onnx.py --size small --outdir <输出目录>

产出（opset 17，导出后断言 IR<=9，超限单字节补丁）：
  muscriptor_<size>_conditioner.onnx
      IN  mel_power [1, T, 512] float32（power=1.0 幅度谱，非 log）
          inst_idx  [1] int64（embedding 行号；官方 None 路径恒为 1）
          ds_idx    [1] int64（同上恒为 1）
      OUT mel_proj [1, T, D] float32（log(mel+1e-6) 后投影；mask 由调用方乘）
          inst_emb  [1, 1, D] / ds_emb [1, 1, D]
  muscriptor_<size>_prefill.onnx
      IN  tokens [1, S] int64（含 initial token）
          cond   [1, Tc, D] float32（mel_proj+inst_emb+ds_emb 拼接，Tc=502）
          cache  [2, L, 1, Smax, H, Dh] float32（全零起；offset 恒 0）
      OUT logits [1, S, card] float32（已去掉 prepend 段）
          cache  [2, L, 1, Smax, H, Dh] float32
  muscriptor_<size>_decode.onnx
      IN  token  [1, 1] int64
          cache  [2, L, 1, Smax, H, Dh] float32
          pos    [1] int64（本 token 的绝对位置）
      OUT logits [1, 1, card] float32
          cache  [2, L, 1, Smax, H, Dh] float32

口径对齐（与 torch 侧逐位可比）：
  - fp32、无 autocast；logits[:, 1393:] = -inf 的 mask 在 ONNX 之外做（同 torch）
  - 贪心解码、cfg_coef=1.0、beam=1、prelude_forcing=True（CLI 默认路径）
  - beat grid 检测（beat_this）不进 ONNX：入口用 mode=False，MIDI 用占位 tempo
"""

import argparse
import os
import sys

import torch

SMAX = 2600          # cond 502 + max_gen_len 2000 + 富余
OPSTABLE = 17
MAX_IR = 9           # 铁律 O：Pascal 栈 ORT 1.16.3 上限


# ---------------------------------------------------------------- wrappers
class CondWrap(torch.nn.Module):
    """mel_cond.output_proj(log(mel+eps)) + inst/ds embedding 查表。"""

    def __init__(self, model):
        super().__init__()
        self.model = model  # LMModel

    def forward(self, mel_power, inst_idx, ds_idx):
        cp = self.model.condition_provider
        mel_cond = cp.conditioners["self_wav"]
        inst_cond = cp.conditioners["instrument_group"]
        ds_cond = cp.conditioners["dataset_name"]
        mel = torch.log(mel_power + 1e-6)
        proj = mel_cond.output_proj(mel)              # [1, T, D]
        inst = inst_cond.embed(inst_idx).unsqueeze(1)  # [1, 1, D]
        ds = ds_cond.embed(ds_idx).unsqueeze(1)        # [1, 1, D]
        return proj, inst, ds


class _CacheStateMixin:
    def _prepare(self, model):
        """init_states 给每个 stateful 子模块写 _module_absolute_name，
        否则 get_state() 直接返回 None，手工构的 state dict 全是死数据
        （cache/位置编码被绕过，图退化成无 cache 版）。"""
        from muscriptor.modules.streaming import init_states
        init_states(model, 1, SMAX)

    def _build_state(self, caches, offset):
        """把 [2, L, 1, Smax, H, Dh] 拆成 muscriptor 的 ModelState dict。

        offset: prefill 传 int 0；decode 传 pos 张量 [1]（导出为动态 Slice）。
        """
        state = {"transformer": {"offsets": offset if torch.is_tensor(offset)
                                 else torch.zeros(1, dtype=torch.long)}}
        for i in range(len(self.model.transformer.layers)):
            state["transformer.layers.%d.self_attn" % i] = {
                "cache": caches[:, i],              # [2, 1, Smax, H, Dh]
                "offset": offset,
            }
        return state

    def _pack(self, state):
        L = len(self.model.transformer.layers)
        return torch.stack(
            [state["transformer.layers.%d.self_attn" % i]["cache"] for i in range(L)],
            dim=1,
        )


class PrefillWrap(_CacheStateMixin, torch.nn.Module):
    """首步：cond prepend + tokens 全序列前向，is_causal。"""

    def __init__(self, model):
        super().__init__()
        self.model = model
        self._prepare(model)

    def forward(self, tokens, cond, caches):
        m = self.model
        input_ = m.emb(tokens)
        input_ = torch.cat([cond.to(input_.dtype), input_], dim=1)
        Tc = cond.shape[1]
        state = self._build_state(caches, torch.zeros(1, dtype=torch.long))
        out = m.transformer(input_, model_state=state)
        out = m.out_norm(out)
        logits = m.linear(out)[:, Tc:]                 # 去掉 prepend 段
        return logits, self._pack(state)

class DecodeWrap(_CacheStateMixin, torch.nn.Module):
    """增量步：单 token + cache，位置由 pos 给出。"""

    def __init__(self, model):
        super().__init__()
        self.model = model
        self._prepare(model)

    def forward(self, token, caches, pos):
        m = self.model
        input_ = m.emb(token)                          # [1, 1, D]
        state = self._build_state(caches, pos)
        out = m.transformer(input_, model_state=state)
        logits = m.linear(m.out_norm(out))
        return logits, self._pack(state)


# ---------------------------------------------------------------- helpers
def patch_ir_to_9(path):
    """ONNX IR 超 9 时单字节补丁（铁律 O：varint 定长、零语义、可逆）。"""
    with open(path, "rb") as f:
        head = f.read(8)
    ir = head[1] if head[1] < 0x80 else None
    if ir is None or ir <= MAX_IR:
        return ir
    with open(path, "r+b") as f:
        f.seek(1)
        f.write(bytes([MAX_IR]))
    return MAX_IR


def export_all(size, weights, outdir):
    from muscriptor.transcription_model import TranscriptionModel

    tm = TranscriptionModel.load_model(weights, device="cpu", dtype="float32")
    model = tm._model
    model.eval()
    cfg_dim = model.dim
    card = model.linear.out_features
    L = len(model.transformer.layers)
    H = model.transformer.layers[0].self_attn.num_heads
    Dh = model.transformer.layers[0].self_attn.dim_per_head
    print("[cfg] size=%s dim=%d card=%d L=%d H=%d Dh=%d" % (size, cfg_dim, card, L, H, Dh))
    assert card in (1393, 1395), "unexpected card %d" % card

    os.makedirs(outdir, exist_ok=True)
    dummy = dict(
        tokens=torch.zeros(1, 4, dtype=torch.long),
        cond=torch.zeros(1, 503, cfg_dim),
        token=torch.zeros(1, 1, dtype=torch.long),
        pos=torch.zeros(1, dtype=torch.long),
        caches=torch.zeros(2, L, 1, SMAX, H, Dh),
        mel_power=torch.ones(1, 500, 512),
        inst_idx=torch.ones(1, dtype=torch.long),
        ds_idx=torch.ones(1, dtype=torch.long),
    )

    with torch.no_grad():
        # ---- conditioner -------------------------------------------------
        cond_wrap = CondWrap(model)
        p = os.path.join(outdir, "muscriptor_%s_conditioner.onnx" % size)
        torch.onnx.export(
            cond_wrap, (dummy["mel_power"], dummy["inst_idx"], dummy["ds_idx"]), p,
            opset_version=OPSTABLE,
            input_names=["mel_power", "inst_idx", "ds_idx"],
            output_names=["mel_proj", "inst_emb", "ds_emb"],
            dynamic_axes={"mel_power": {1: "T"}, "mel_proj": {1: "T"}},
        )
        print("[ok] conditioner IR=%s" % patch_ir_to_9(p))

        # ---- prefill -----------------------------------------------------
        pre_wrap = PrefillWrap(model)
        p = os.path.join(outdir, "muscriptor_%s_prefill.onnx" % size)
        torch.onnx.export(
            pre_wrap, (dummy["tokens"], dummy["cond"], dummy["caches"]), p,
            opset_version=OPSTABLE,
            input_names=["tokens", "cond", "cache"],
            output_names=["logits", "cache_out"],
            dynamic_axes={"tokens": {1: "S"}, "logits": {1: "S"}},
        )
        print("[ok] prefill IR=%s" % patch_ir_to_9(p))

        # ---- decode ------------------------------------------------------
        dec_wrap = DecodeWrap(model)
        p = os.path.join(outdir, "muscriptor_%s_decode.onnx" % size)
        torch.onnx.export(
            dec_wrap, (dummy["token"], dummy["caches"], dummy["pos"]), p,
            opset_version=OPSTABLE,
            input_names=["token", "cache", "pos"],
            output_names=["logits", "cache_out"],
        )
        print("[ok] decode IR=%s" % patch_ir_to_9(p))

    # ---- 导出后自检：图 IO 数量与命名 --------------------------------
    import onnx
    for kind in ("conditioner", "prefill", "decode"):
        p = os.path.join(outdir, "muscriptor_%s_%s.onnx" % (size, kind))
        m = onnx.load(p, load_external_data=False)
        names = [i.name for i in m.graph.input] + [o.name for o in m.graph.output]
        assert len(names) == len(set(names)), "duplicate IO names in %s" % p
        print("[check] %s IO=%s ir=%d" % (kind, names, m.ir_version))
    print("[done] size=%s -> %s" % (size, outdir))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", required=True, choices=("small", "medium", "large"))
    ap.add_argument("--weights", default=None,
                    help="本地 model.safetensors 路径；默认 models/muscriptor/<size>/")
    ap.add_argument("--outdir", required=True)
    a = ap.parse_args()
    weights = a.weights or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "models", "muscriptor",
        a.size, "model.safetensors")
    assert os.path.isfile(weights), "weights not found: %s" % weights
    export_all(a.size, weights, a.outdir)


if __name__ == "__main__":
    main()
