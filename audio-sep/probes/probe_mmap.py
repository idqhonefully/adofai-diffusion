import torch, traceback
ckpt=r"D:\last_bak\OSU_model\model.ckpt"
try:
    o=torch.load(ckpt, map_location="cpu", mmap=True, weights_only=False)
    print("MMAP_OK type", type(o))
except Exception as e:
    print("MMAP_FAIL:", repr(e))
