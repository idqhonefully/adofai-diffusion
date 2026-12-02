# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
import torch, traceback
ckpt=r"<DATA>\model.ckpt"
print("loading mmap...", flush=True)
o=torch.load(ckpt, map_location="cpu", mmap=True, weights_only=False)
print("TOP TYPE:", type(o), flush=True)
if isinstance(o, dict):
    print("TOP KEYS:", list(o.keys()), flush=True)
    # lightning keys
    for k in ['epoch','global_step','pytorch-lightning_version','state_dict','hyper_parameters','optimizer_states']:
        if k in o:
            v=o[k]
            if k=='state_dict':
                print(f"  state_dict: {len(v)} tensors", flush=True)
            else:
                print(f"  {k}: {v if not hasattr(v,'keys') else list(v.keys())[:5]}", flush=True)
    sd = o.get('state_dict', o)
    if isinstance(sd, dict):
        keys=list(sd.keys())
        print("NUM KEYS:", len(keys), flush=True)
        # show a sample + find output-related
        for k in keys[:10]:
            t=sd[k]
            print("  ", k, tuple(t.shape) if hasattr(t,'shape') else type(t), flush=True)
        # find output/head/final/proj/conv out layers
        out_keys=[k for k in keys if any(w in k.lower() for w in ['out','head','final','proj','fc','classifier','conv_1d','output'])]
        print("=== candidate OUTPUT layers ===", flush=True)
        for k in out_keys[-30:]:
            t=sd[k]
            print("  ", k, tuple(t.shape) if hasattr(t,'shape') else type(t), flush=True)
        # find s4 / unet markers
        print("has unet_model.input_blocks:", any('unet_model.input_blocks' in k for k in keys), flush=True)
        print("has s4_model:", any('s4' in k.lower() for k in keys), flush=True)
        print("has model.diffusion_model (sd):", any('diffusion_model' in k for k in keys), flush=True)
