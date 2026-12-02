"""MuScriptor torch-free 转谱入口（ONNX Runtime）。

替代 `python -m muscriptor transcribe`（CLI 默认路径）：
  greedy 解码、cfg_coef=1.0、beam_size=1、prelude_forcing=True、batch=1。
beat grid 检测（beat_this/torch）不在 ONNX 范围：本入口等价于
detect_tempo=False，MIDI 用占位 tempo（事件时间不受影响）。

用法：
  python -m mus_onnx.transcribe in.wav -o out.mid --size small [--format json]
"""

import argparse
import io
import json
import math
import os
import sys
import warnings

import numpy as np
import onnxruntime as ort

# 压掉 CUDA EP 的 W 级警告（ScatterND 原子归约提示等）。这些警告在 Windows 上
# 以 UTF-16LE 写 stderr，前端按 UTF-8 解码会显示成一堆空格（2026-10-19 实测）。
ort.set_default_logger_severity(3)

from mus_onnx.mel import wav_to_power_mel, length_to_mask_np, load_window_fb, SR, FRAME_RATE, HOP
from mus_onnx.events import (
    ChunkBoundary,
    OpenNoteTracker,
    ProgressEvent,
    decode_model_tokens,
)
from mus_onnx.tokenizer.mt3 import MT3Tokenizer
from mus_onnx.tokenizer.notes import DRUM_PROGRAM
from mus_onnx.utils.midi import notes_to_midi

SEGMENT_DURATION = 5.0
MAX_GEN_LEN = 2000
SMAX = 2600           # cond 503 + max_gen_len 2000 + 富余；须与导出脚本一致
COND_LEN = 503        # 501 mel 帧 + inst 1 + ds 1（1+80000/160=501）

# 与 muscriptor.transcription_model._CONFIGS 对齐（导出侧唯一口径）
_CONFIGS = {
    "small":  dict(dim=768,  num_heads=12, num_layers=14, card=1393),
    "medium": dict(dim=1024, num_heads=16, num_layers=24, card=1395),
    "large":  dict(dim=1536, num_heads=24, num_layers=48, card=1395),
}
INST_IDX = 1          # 官方 None 路径：tokenize(None)->[-1]->+1=0->embed(0+1)=行1
DS_IDX = 1


class OrtTranscriber:
    def __init__(self, model_dir, size, providers=None):
        cfg = _CONFIGS[size]
        self.size = size
        self.dim = cfg["dim"]
        self.card = cfg["card"]
        self.L = cfg["num_layers"]
        self.H = cfg["num_heads"]
        self.Dh = self.dim // self.H
        so = ort.SessionOptions()
        so.log_severity_level = 3
        providers = providers or ["CUDAExecutionProvider", "CPUExecutionProvider"]
        p = lambda k: "%s/muscriptor_%s_%s.onnx" % (model_dir, size, k)
        self.cond = ort.InferenceSession(p("conditioner"), so, providers=providers)
        self.pre = ort.InferenceSession(p("prefill"), so, providers=providers)
        self.dec = ort.InferenceSession(p("decode"), so, providers=providers)
        # window/fb：优先 melfb.npz（打包布局），回落 model.safetensors（开发布局）
        self.win, self.fb = load_window_fb(model_dir)
        self.tok = MT3Tokenizer(
            instrument_vocabulary="MT3_FULL_PLUS", max_shift_steps=1001)
        self.eos_id = self.tok.eos_id
        self.frame_rate = self.tok.frame_rate
        # program -> 可读组名（复刻 _build_instrument_for_program）
        self._instrument_for_program = self._build_instrument_for_program()
        self._inst_to_program = self._build_inst_to_program()

    # ------------------------------------------------------------ 装配
    def _build_instrument_for_program(self):
        from mus_onnx.tokenizer.mt3 import MT3_FULL_PLUS_GROUP_NAMES

        group_map = self.tok.group_program_map
        program_to_name = {}
        for name, gid in MT3_FULL_PLUS_GROUP_NAMES.items():
            if gid in group_map and group_map[gid]:
                program_to_name[group_map[gid][0]] = name

        def lookup(program):
            if program == DRUM_PROGRAM:
                return "drums"
            return program_to_name.get(program, "program_%d" % program)

        return lookup

    def _build_inst_to_program(self):
        from mus_onnx.tokenizer.mt3 import MT3_FULL_PLUS_GROUP_NAMES

        group_map = self.tok.group_program_map
        return {
            name: group_map[gid][0]
            for name, gid in MT3_FULL_PLUS_GROUP_NAMES.items()
            if gid in group_map and group_map[gid]
        }

    def _program_for_instrument(self, instrument):
        if instrument in self._inst_to_program:
            return self._inst_to_program[instrument]
        if instrument.startswith("program_"):
            return int(instrument.removeprefix("program_"))
        raise ValueError("Unknown instrument name: %r" % instrument)

    # ------------------------------------------------------------ 条件
    def build_conditions(self, chunk, actual_samples):
        """chunk: [80000] 16k mono（已 pad）。返回 cond [1, 502, dim] 与有效帧数。

        🔴 actual_samples 必须传 **pad 后**的长度（官方 _build_conditions 的
        T = wav.shape[-1] 就是 pad 后的 chunk 长度）：官方对末尾不满 5s 的
        chunk 先 F.pad 到 80000 再算 mask，pad 区 cond 行保留
        proj(log(1e-6)) 常数向量而不清零。传真实样本数会把 201 帧 cond 行
        清零，cond 差 ~8.8，足以翻转自回归 argmax（2026-10-18 实测）。
        """
        mel_power = wav_to_power_mel(chunk, window=self.win, fb=self.fb)
        T = mel_power.shape[0]
        proj, inst, ds = self.cond.run(
            None,
            {
                "mel_power": mel_power[None].astype(np.float32),
                "inst_idx": np.array([INST_IDX], dtype=np.int64),
                "ds_idx": np.array([DS_IDX], dtype=np.int64),
            },
        )
        mask = length_to_mask_np(actual_samples, T)          # [T]
        proj = proj * mask[None, :, None]                    # [1, T, dim]
        # 🔴 布局对齐 LMModel.forward：for cond in condition_tensors.values()
        #    input_ = cat([cond, input_])——逐个插到最前。values() 序为
        #    [instrument_group, dataset_name, self_wav]，故最终：
        #    [mel_proj, ds_emb, inst_emb, emb(seq)]
        cond = np.concatenate(
            [proj, ds.astype(np.float32), inst.astype(np.float32)], axis=1)
        assert cond.shape == (1, COND_LEN, self.dim), cond.shape
        return cond

    # ------------------------------------------------------------ 生成
    def _generate_chunk(self, cond, prompt_ids):
        """跑一个 chunk 的完整自回归生成，yield token（含 prompt 回放）。"""
        card = self.card
        seq = [card] + list(prompt_ids or [])
        cache = np.zeros((2, self.L, 1, SMAX, self.H, self.Dh), dtype=np.float32)
        logits, cache = self.pre.run(
            None,
            {
                "tokens": np.array([seq], dtype=np.int64),
                "cond": cond,
                "cache": cache,
            },
        )
        pos = cond.shape[1] + len(seq)                       # 下一 decode 位置
        for t in prompt_ids or []:                           # prompt 回放（prelude forcing）
            yield t
        for _step in range(MAX_GEN_LEN - len(seq) + 1):
            logits_last = np.asarray(logits[0, -1, :], dtype=np.float32).copy()
            logits_last[1393:] = -np.inf                     # 同 torch _compute_logits
            nxt = int(np.argmax(logits_last))
            if nxt == self.eos_id:
                return
            seq.append(nxt)
            yield nxt
            logits, cache = self.dec.run(
                None,
                {
                    "token": np.array([[nxt]], dtype=np.int64),
                    "cache": cache,
                    "pos": np.array([pos], dtype=np.int64),
                },
            )
            pos += 1

    def transcribe_events(self, wav, orig_sr=SR, on_progress=None):
        """wav: [T] 或 [C,T] float32（任意 sr，内部统一 16k）。yield 事件。"""
        wav = np.asarray(wav, dtype=np.float32)
        if wav.ndim == 2:
            wav = wav.mean(axis=0)
        if orig_sr != SR and orig_sr > 0:
            from mus_onnx.resample import resample_frac
            wav = resample_frac(wav, int(orig_sr), SR)
        total = wav.shape[-1]
        seg = int(SEGMENT_DURATION * SR)
        n_chunks = max(1, math.ceil(total / seg))

        conds = []
        for i in range(n_chunks):
            chunk = wav[i * seg:(i + 1) * seg]
            actual = chunk.shape[-1]
            if actual < seg:
                chunk = np.pad(chunk, (0, seg - actual))
            # 🔴 传 pad 后的长度：官方 _build_conditions 的 T 取 pad 后的
            # chunk.shape[-1]（见 build_conditions docstring）
            conds.append(self.build_conditions(chunk, seg))

        # 外层 tracker 只服务 prelude forcing（内层 decode 自带 tracker）
        tracker = OpenNoteTracker(self.tok._vocab, self.frame_rate)

        def gen():
            yield ProgressEvent(completed=0, total=n_chunks)
            for i in range(n_chunks):
                next_seek = (i + 1) * SEGMENT_DURATION if i + 1 < n_chunks else None
                bnd = ChunkBoundary(i * SEGMENT_DURATION, next_seek)
                tracker.feed(bnd)
                prompt = []
                if i > 0:
                    prompt = list(self.tok.tie_section_token_ids(tracker.open_keys()))
                yield bnd
                for tok in self._generate_chunk(conds[i], prompt):
                    tracker.feed(tok)
                    yield tok
                yield ProgressEvent(completed=i + 1, total=n_chunks)

        yield from decode_model_tokens(
            gen(), self.tok._vocab, self._instrument_for_program,
            frame_rate=self.frame_rate)

    # ------------------------------------------------------------ MIDI
    def events_to_midi_bytes(self, events):
        notes = []
        open_notes = {}
        program_names = {}
        for ev in events:
            if isinstance(ev, ProgressEvent):
                continue
            if isinstance(ev, ChunkBoundary):
                continue
            kind = type(ev).__name__
            if kind == "NoteStartEvent":
                is_drum = ev.instrument == "drums"
                program = DRUM_PROGRAM if is_drum else self._program_for_instrument(
                    ev.instrument)
                program_names[program] = ev.instrument.replace("_", " ")
                from mus_onnx.tokenizer.notes import Note
                note = Note(is_drum=is_drum, program=program,
                            onset=ev.start_time, offset=ev.start_time, pitch=ev.pitch)
                open_notes[ev.index] = note
            else:  # NoteEndEvent
                note = open_notes.pop(ev.start_event_index)
                note.offset = ev.end_time
                notes.append(note)
        from mus_onnx.tokenizer.notes import validate_notes, trim_overlapping_notes
        notes = validate_notes(notes, fix=True)
        notes = trim_overlapping_notes(notes, sort=True)
        midi = notes_to_midi(notes, program_names=program_names, beat_grid=None)
        buf = io.BytesIO()
        midi.save(file=buf)
        return buf.getvalue()


# ------------------------------------------------------------ CLI
def _load_wav(path):
    import wave
    w = wave.open(str(path), "rb")
    n_ch, sr, width, n = (w.getnchannels(), w.getframerate(),
                          w.getsampwidth(), w.getnframes())
    raw = w.readframes(n)
    if width == 2:
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / float(1 << 31)
    elif width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError("unsupported sampwidth %d" % width)
    data = data.reshape(-1, n_ch).T                          # [C, T]
    return data, sr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--size", default="small", choices=tuple(_CONFIGS))
    ap.add_argument("--model-dir", default=None,
                    help="ONNX+checkpoint 目录（含 muscriptor_<size>_*.onnx 与 "
                         "model.safetensors）；默认 <本文件上级>/models/muscriptor/<size>")
    ap.add_argument("--format", default="midi", choices=("midi", "json"))
    ap.add_argument("--device", default="cuda")
    a = ap.parse_args()
    here = __file__.rsplit("/", 1)[0].rsplit("\\", 1)[0]
    model_dir = a.model_dir or (here + "/../models/muscriptor/" + a.size)
    providers = (["CUDAExecutionProvider", "CPUExecutionProvider"]
                 if a.device != "cpu" else ["CPUExecutionProvider"])
    tr = OrtTranscriber(model_dir, a.size, providers=providers)
    wav, sr = _load_wav(a.audio)
    events = list(tr.transcribe_events(wav, orig_sr=sr))
    if a.format == "json":
        payload = [_ev_to_dict(e) for e in events]
        out = json.dumps(payload)
        if a.output:
            open(a.output, "w", encoding="utf-8").write(out)
        else:
            sys.stdout.write(out + "\n")
        return
    midi = tr.events_to_midi_bytes(events)
    out = a.output or (a.audio + ".mid")
    with open(out, "wb") as f:
        f.write(midi)
    print("saved %s (%d bytes)" % (out, len(midi)), file=sys.stderr)


def _ev_to_dict(ev):
    kind = type(ev).__name__
    if kind == "NoteStartEvent":
        return dict(type="note_start", pitch=ev.pitch, time=ev.start_time,
                    index=ev.index, instrument=ev.instrument)
    if kind == "NoteEndEvent":
        return dict(type="note_end", time=ev.end_time, index=ev.start_event_index)
    if kind == "ChunkBoundary":
        return dict(type="boundary", seek=ev.seek_time, next=ev.next_seek_time)
    if kind == "ProgressEvent":
        return dict(type="progress", completed=ev.completed, total=ev.total)
    return dict(type=kind)


if __name__ == "__main__":
    main()
