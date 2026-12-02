# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""train_onset_bsr.py — 用 BSR 6 通道 mel 重训 OnsetNet（让模型认 BSR 这手"好字"）。

与 train_onset.py 的唯一差异：
  · 输入 6 通道 mel 由 demucs_mel（Demucs 分离）换成 bsr_mel（BSR 分离，已离线预计算）。
  · 标签（来自 .adofai 的 onset 真值）完全不变 —— 仅改输入分布 Demucs→BSR。
  · beat_grid 支持移除（本重训 in_channels=6，保持与原 ONNX 架构一致）。

用法（mus_env，唯一带 CUDA torch 的解释器）：
  audio-sep/mus_env/Scripts/python.exe audio-sep/train_onset.py --epochs 60
  界面上点「开始训练」等价于上面这条（参数由界面传）。

⚠ 本文件由 last_bak 的原训练脚本搬来，只改了三处路径默认值（ROOT / 缓存目录 /
  --out / --init）与一个没被调用的 `import librosa`，训练逻辑逐字未动 ——
  以后要跟上游对齐，只比这几处即可。
"""
from __future__ import annotations
import os, sys, glob, json, argparse, shutil, time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.utils.data as td
import threading
import queue
import random
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]          # = audio-sep/
sys.path.insert(0, str(ROOT / "training"))
sys.path.insert(0, str(ROOT))
# BSR 7 通道 mel 缓存：位置由 dataset_locator 统一判定（本树 → 指针文件 → 环境变量），
# 必须在 import bsr_mel 之前定好 —— 那份模块在 import 期就定下了这个常量。
from dataset_locator import resolve_cache  # noqa: E402
os.environ.setdefault("BSR_CACHE_DIR", resolve_cache())
os.environ.setdefault("MKL_THREADING_LAYER", "sequential")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("KMP_AFFINITY", "disabled")
torch.set_num_threads(1)

# ⚠ 上游这里有一句 `import librosa`，但全文件没有任何一行调用它（mel 一律走预计算
#   缓存）⇒ 去掉。mus_env 是唯一带 CUDA torch 的解释器，里面并没有 librosa。
from adofai_parse import load_adofai
from chart_repr import adofai_to_dense, SR, HOP
from onset_net import OnsetNet, normalize_mel
from bsr_mel import bsr_mel, HOP_MS_ONSET, HOP_ONSET, STEMS, release_sep, bsr_cache_path
from device_util import get_safe_device

N_MELS = 128
DEVICE = get_safe_device()


def _pairs(train_dir):
    if isinstance(train_dir, (list, tuple)):
        dirs = [str(d) for d in train_dir]
    else:
        dirs = [d for d in str(train_dir).split(os.pathsep) if d]
    pairs = []
    seen = set()
    for td_ in dirs:
        if not os.path.isdir(td_):
            print(f"[pairs] 跳过不存在的目录: {td_}")
            continue
        for name in sorted(os.listdir(td_)):
            d = os.path.join(td_, name)
            if not os.path.isdir(d):
                continue
            key = os.path.basename(os.path.normpath(d))
            if key in seen:
                continue
            og = sorted([os.path.join(d, f) for f in os.listdir(d)
                         if f.lower().endswith(('.ogg', '.mp3', '.wav'))])
            ad = sorted([os.path.join(d, f) for f in os.listdir(d)
                         if f.lower().endswith('.adofai')])
            if og and ad:
                seen.add(key)
                pairs.append((og[0], ad[0]))
    print(f"[pairs] 配对 {len(pairs)} 首 (来自 {len(dirs)} 个目录)")
    return pairs


def build_samples(train_dir, chunk=512, stride=256, limit=0):
    """返回 (refs, targets, pos_weight)。mel 来自预计算 BSR 缓存（离线算出）。

    `limit` > 0 时只用前 N 首（试跑/冒烟用，不影响正式全量训练）。
    """
    refs, targets = [], []
    np_sum = 0.0
    np_count = 0
    last_err = None                      # 全都没成时，把真正的原因原样报出来
    pairs = _pairs(train_dir)
    if limit and limit > 0:
        pairs = pairs[:limit]
        print(f"[pairs] 试跑模式：只用前 {len(pairs)} 首", flush=True)
    total = len(pairs)
    for idx, (ogg, adf) in enumerate(pairs):
        try:
            lvl = load_adofai(adf)
            if not isinstance(lvl, dict):
                print(f"[bsr] 跳过 {idx+1}/{total} (非合法谱面): {os.path.basename(ogg)}")
                continue
            cp = bsr_cache_path(ogg)
            if cp and os.path.exists(cp):
                print(f"[bsr] 已备好 {idx+1}/{total}: {os.path.basename(ogg)}", flush=True)
            else:
                # 没有缓存就现场分离（走出谱用的同一套 ONNX 链路），算完落盘下次直接命中。
                # 第一次训练会明显慢，这是正常的，不是卡死。
                print(f"[bsr] 正在分离 {idx+1}/{total}: {os.path.basename(ogg)}"
                      f"（第一次要逐首准备，算完就存下来）", flush=True)
            mel = bsr_mel(ogg)                       # (7,128,T) @ hop128（预计算 BSR）
            T = mel.shape[2]
            dense = adofai_to_dense(lvl, T, hop_ms=HOP_MS_ONSET)  # (3,T) @ hop128
            if dense.sum() == 0:
                continue
            onset = dense[0:1]                       # (1,T) 真值热图
            for s in range(0, max(1, T - chunk) + 1, stride):
                if s + chunk <= T:
                    refs.append((cp, s, chunk))
                    targets.append(onset[:, s:s + chunk])
                    np_sum += float(onset[:, s:s + chunk].sum())
                    np_count += chunk
        except Exception as e:
            last_err = e
            print(f"[warn] skip {os.path.basename(ogg)}: {e}")
            continue
    release_sep()
    if not refs:
        # 一首都没成：直接把真正的原因说出来（分离模型没下 / 谱面无效 / 配不上对），
        # 别只丢一句"没有可用样本"让用户猜。
        if last_err is not None:
            print(f"[err] 没能拿到训练样本：{last_err}")
        else:
            print("[err] 没能拿到训练样本：数据集里没有「音频 + 同名谱面」配好对的歌。")
        return refs, targets, 1.0
    if np_count:
        frac_pos = np_sum / np_count
        pos_weight = min(100.0, max(1.0, (1.0 - frac_pos) / max(frac_pos, 1e-4)))
        print(f"[data] 切块数={len(refs)}  正类占比≈{frac_pos:.4f}  pos_weight={pos_weight:.1f}")
    else:
        pos_weight = 1.0
        print(f"[data] 切块数={len(refs)}  (无正类样本, pos_weight=1.0)")
    return refs, targets, pos_weight


class OnsetDataset(td.Dataset):
    def __init__(self, refs, targets):
        self.refs = refs
        self.targets = targets

    def __len__(self):
        return len(self.refs)

    def __getitem__(self, i):
        mel_path, s, cl = self.refs[i]
        mel = np.load(mel_path, mmap_mode="r")          # (7,128,T)
        mel_c = np.asarray(mel[:, :, s:s + cl])         # (6,128,cl)
        tgt = self.targets[i]
        return normalize_mel(torch.from_numpy(mel_c.astype("float32"))), \
               torch.from_numpy(tgt.astype("float32"))


class PrefetchLoader:
    def __init__(self, dataset, batch_size, prefetch=3, n_io_threads=16):
        self.dataset = dataset
        self.bs = batch_size
        self.n = len(dataset)
        self.nb = max(1, self.n // batch_size)
        self.q = queue.Queue(maxsize=prefetch)
        self.executor = ThreadPoolExecutor(max_workers=n_io_threads)
        self._order = list(range(self.n))
        random.shuffle(self._order)
        self._pos = 0
        self._produced = 0
        self._stop = False
        self._producer = threading.Thread(target=self._produce, daemon=True)
        self._producer.start()

    def _produce(self):
        while not self._stop and self._produced < self.nb:
            idxs = self._order[self._pos:self._pos + self.bs]
            self._pos += len(idxs)
            try:
                futures = [self.executor.submit(self.dataset.__getitem__, i) for i in idxs]
                batch = [f.result() for f in futures]
            except Exception as e:
                print(f"[prefetch] 批次加载失败: {e}", flush=True)
                self._stop = True
                break
            mels = torch.stack([b[0] for b in batch])
            tgts = torch.stack([b[1] for b in batch])
            self.q.put((mels, tgts))
            self._produced += 1
        self.q.put(None)

    def __iter__(self):
        return self

    def __next__(self):
        item = self.q.get()
        if item is None:
            raise StopIteration
        return item

    def __len__(self):
        return self.nb

    def close(self):
        self._stop = True
        try:
            self.executor.shutdown(wait=False)
        except Exception:
            pass


def _default_train_dirs() -> str:
    """训练数据根：每首一个子文件夹（音频 + .adofai）。

    判定只在 `training/dataset_locator.py` 一处（界面体检问的是同一个模块），
    免得出现"界面说找到了、训练却说没数据"。
    """
    from dataset_locator import resolve
    return resolve()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train_dir",
                    default=os.environ.get("ADOFAI_TRAIN_DIR") or _default_train_dirs(),
                    help="训练数据目录（每首一个子文件夹: 音频+谱面）。"
                         "默认取第一个存在的 melody/vocal 组合。")
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--batch", type=int, default=16)
    # lr 默认值随模式走：微调用小步（别把主人已有的模型冲跑），从零训练用常规步长
    ap.add_argument("--lr", type=float, default=None,
                    help="学习率；不传则微调=3e-4、从头=1e-3")
    ap.add_argument("--chunk", type=int, default=1024)
    ap.add_argument("--stride", type=int, default=512)
    # 🔴 两种练法，默认**微调**：
    #   finetune = 在主人现有模型（models/osn1/onset_net_bsr.pt）上继续练，
    #              产物另存 .run.pt，**绝不覆盖**那份正式权重；
    #   scratch  = 从零训练（不用任何起点权重），只有主人明确选它才会走这条路。
    _canon = ROOT / "models" / "osn1" / "onset_net_bsr.pt"
    ap.add_argument("--mode", choices=("finetune", "scratch"), default="finetune",
                    help="finetune=模型微调，在现有模型上继续练（默认）；scratch=模型重训，从零开始")
    ap.add_argument("--out", default=str(ROOT / "models" / "osn1" / "onset_net_bsr.run.pt"))
    ap.add_argument("--init", default=str(_canon),
                    help="微调起点权重（--mode finetune 时必须存在，缺失就报错退出，"
                         "不会偷偷改成从头训）")
    ap.add_argument("--promote", action="store_true",
                    help="练完把产物转正（备份旧文件后替换 onset_net_bsr.pt）。"
                         "不加就只留 .run.pt，正式权重一个字节都不动。")
    ap.add_argument("--min_lr", type=float, default=1e-5)
    ap.add_argument("--limit", type=int, default=0,
                    help="只用前 N 首（试跑用；0 = 全量）")
    a = ap.parse_args()
    if a.lr is None:
        a.lr = 3e-4 if a.mode == "finetune" else 1e-3

    in_ch = len(STEMS)   # 7（BSR 7 通道，无 beat_grid）
    out = a.out
    best_path = str(Path(out).with_name(Path(out).stem + ".best.pt"))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    print(f"[cfg] device={DEVICE}  mode={a.mode}  lr={a.lr:g}  train_dir={a.train_dir}  in_ch={in_ch}")
    # 起点权重先查一遍再干活：缺了就没必要花几分钟去读缓存/切块，直接说清楚。
    if a.mode == "finetune" and (not a.init or not os.path.exists(a.init)):
        print(f"[err] 微调模式找不到起点权重: {a.init or '(空)'}")
        print("      请先恢复 models/osn1/onset_net_bsr.pt；"
              "确实要从零重训请显式选择「模型重训」（--mode scratch）。")
        return

    mels, targets, pos_weight = build_samples(a.train_dir, a.chunk, a.stride, a.limit)
    if not mels:
        return                      # 具体原因 build_samples 已经 [err] 说过了

    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    ds = OnsetDataset(mels, targets)
    _io_threads = max(1, (os.cpu_count() or 8) - 4)
    print(f"[loader] 多线程预取: io_threads={_io_threads} batch={a.batch} prefetch=3")

    model = OnsetNet(n_mels=N_MELS, in_channels=in_ch).to(DEVICE)
    if a.mode == "finetune":
        # 微调就该从主人的模型出发。起点缺失/坏掉时**报错退出**，绝不静默改成从头训
        # —— 那等于背着主人把模型重练（2026-10-30 事故的同类问题）。
        if not a.init or not os.path.exists(a.init):
            print(f"[err] 微调模式找不到起点权重: {a.init or '(空)'}")
            print("      请先恢复 models/osn1/onset_net_bsr.pt；"
                  "确实要从零重训请显式选择「模型重训」（--mode scratch）。")
            return
        try:
            model.load_state_dict(torch.load(a.init, map_location=DEVICE))
        except Exception as e:
            print(f"[err] 起点权重加载失败: {e}")
            print("      不会被自动替成模型重训；请检查该文件，或用 --mode scratch 明确走模型重训。")
            return
        print(f"[init] 在你的模型上继续练（微调）: {a.init}")
    else:
        print("[init] 模型重训：不使用任何起点权重（会练出一个全新模型）")
    n_params = sum(p.numel() for p in model.parameters())
    print(f"[model] OnsetNet 参数={n_params:,}  in_channels={in_ch} (BSR 7通道)")

    criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([pos_weight], device=DEVICE))
    opt = torch.optim.Adam(model.parameters(), lr=a.lr)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs, eta_min=a.min_lr)

    import time as _time
    _t0 = _time.time()
    best_loss = float("inf")
    best_epoch = -1
    for ep in range(1, a.epochs + 1):
        model.train()
        tot = 0.0
        dl = PrefetchLoader(ds, batch_size=a.batch, prefetch=3, n_io_threads=_io_threads)
        nb = len(dl)
        for bi, (mel, tgt) in enumerate(dl, 1):
            mel, tgt = mel.to(DEVICE), tgt.to(DEVICE)
            opt.zero_grad()
            logits = model(mel)
            loss = criterion(logits, tgt.squeeze(1))
            loss.backward()
            opt.step()
            tot += float(loss.item()) * mel.size(0)
            print(f"  [epoch {ep:03d}/{a.epochs}] batch {bi}/{nb} loss={loss.item():.4f}", flush=True)
        dl.close()
        avg = tot / len(ds)
        _el = _time.time() - _t0
        cur_lr = scheduler.get_last_lr()[0]
        print(f"[epoch {ep:03d}/{a.epochs}] loss={avg:.4f}  lr={cur_lr:.2e}  已用 {_el/60:.1f}min", flush=True)
        scheduler.step()

        if avg < best_loss:
            best_loss = avg
            best_epoch = ep
            torch.save(model.state_dict(), best_path)
            print(f"  -> [best] loss={best_loss:.4f} 已保存 {best_path}", flush=True)
        # 每轮都存最新权重到 a.out，避免中途关机/被杀只留 stale 旧版（原逻辑仅 20/40/60 存）
        torch.save(model.state_dict(), a.out)
        if ep % 20 == 0 or ep == a.epochs:
            print(f"  -> 已保存(末轮/周期) {a.out}", flush=True)
        else:
            print(f"  -> 已保存(最新) {a.out}", flush=True)

    # 转正：只有显式 --promote 才动正式权重，且先按时间戳备份旧文件。
    # 不加这个开关，正式权重一个字节都不会变（铁律：产物另存 .run.pt）。
    if a.promote:
        stamp = time.strftime("%Y%m%d_%H%M")
        if _canon.is_file():
            bak = _canon.with_name(f"{_canon.name}.bak_{stamp}")
            shutil.copy2(_canon, bak)
            print(f"[promote] 旧正式权重已备份 -> {bak.name}", flush=True)
        shutil.copy2(a.out, _canon)
        print(f"[promote] 已转正：{_canon}", flush=True)
        _tail = "已转正替换正式权重"
    else:
        _tail = "正式权重未改动"

    print(f"[done] 训练完成 | best_loss={best_loss:.4f} @ epoch {best_epoch} | 本轮权重: "
          f"{a.out} / {os.path.basename(best_path)}（{_tail}）", flush=True)


if __name__ == "__main__":
    main()
