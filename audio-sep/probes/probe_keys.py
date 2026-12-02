# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
import torch
ckpt=r"<DATA>\model.ckpt"
o=torch.load(ckpt, map_location="cpu", mmap=True, weights_only=False)
sd=o['state_dict']
keys=list(sd.keys())
print("NUM KEYS:", len(keys))
print("=== first 40 keys ===")
for k in keys[:40]:
    t=sd[k]
    print(" ", k, tuple(t.shape) if hasattr(t,'shape') else type(t))
# architecture markers
print("\n=== markers ===")
for marker in ['unet_model','s4_model','model.','net.','diffusion','cond','wave','onset','vae','encoder','decoder','out','head','fc','proj','final','denoise','score']:
    hits=[k for k in keys if k.startswith(marker) or ('.'+marker) in k]
    if hits: print(f"  {marker}: {len(hits)} keys; e.g. {hits[0]}")
# find top-level module prefixes (before first dot)
from collections import Counter
prefixes=Counter(k.split('.')[0] for k in keys)
print("\n=== top-level prefixes ===", dict(prefixes))
# hyper_parameters
hp=o.get('hyper_parameters')
print("\nhyper_parameters type:", type(hp))
if isinstance(hp, dict):
    print("hp keys:", list(hp.keys())[:30])
