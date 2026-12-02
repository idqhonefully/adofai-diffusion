# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
import torch, traceback
ckpt=r"<DATA>\model.ckpt"
try:
    o=torch.load(ckpt, map_location="cpu", mmap=True, weights_only=False)
    print("MMAP_OK type", type(o))
except Exception as e:
    print("MMAP_FAIL:", repr(e))
