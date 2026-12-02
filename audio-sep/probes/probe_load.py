# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
import sys, traceback
print("torch import...", flush=True)
import torch
print("torch", torch.__version__, "cuda", torch.cuda.is_available(), flush=True)
ckpt = r"<DATA>\model.ckpt"
print("loading", ckpt, flush=True)
try:
    obj = torch.load(ckpt, map_location="cpu", weights_only=False)
    print("LOADED type:", type(obj), flush=True)
    if isinstance(obj, dict):
        print("top keys:", list(obj.keys())[:20], flush=True)
        for k in list(obj.keys())[:5]:
            v = obj[k]
            print("  ", k, type(v), (list(v.keys())[:5] if isinstance(v,dict) else (v.shape if hasattr(v,'shape') else '')))
except Exception as e:
    print("TORCH_LOAD_ERROR:", repr(e), flush=True)
    traceback.print_exc()
