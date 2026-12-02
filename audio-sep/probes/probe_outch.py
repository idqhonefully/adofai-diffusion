# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
import torch
ckpt=r"<DATA>\model.ckpt"
o=torch.load(ckpt, map_location="cpu", mmap=True, weights_only=False)
sd=o['state_dict']
def show(sub):
    for k in sorted(sd.keys()):
        if sub in k and ('conv_out' in k or 'conv_in' in k or k.endswith('.weight') and sub in k):
            pass
# targeted
targets = ['first_stage_model.decoder.conv_out','first_stage_model.encoder.conv_in',
           'first_stage_model.encoder.conv_out','first_stage_model.decoder.conv_in',
           'wave_model.conv_in','wave_model.conv_out',
           'unet_model.out','unet_model.conv_out',
           'cond_stage_model.embedding',
           'first_stage_model.quant']
for t in targets:
    hits=[k for k in sd if k.startswith(t)]
    for k in hits:
        print(f"{k}  ->  {tuple(sd[k].shape)}")
print("\n=== all keys containing 'conv_out' ===")
for k in sorted(sd.keys()):
    if 'conv_out' in k: print(" ", k, tuple(sd[k].shape))
print("\n=== all keys containing 'conv_in' ===")
for k in sorted(sd.keys()):
    if 'conv_in' in k: print(" ", k, tuple(sd[k].shape))
print("\n=== cond_stage_model keys ===")
for k in sorted(sd.keys()):
    if 'cond_stage' in k: print(" ", k, tuple(sd[k].shape))
