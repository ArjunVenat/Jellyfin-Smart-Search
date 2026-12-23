"""Direction probe, phase 2: explore more options (throwaway prototype).

Builds on probe.py (same private inputs, data dir, pool, judges and report). Each option adds
"producers" (deep ranked lists per query) and fusions; `search2` writes them all to runs.json so
pool / aijudge / report from probe.py work unchanged.

  python probe2.py decode            # one pass per item: frames at 1 fps + shot cuts (GPU decode)
  python probe2.py shots             # shot list (cuts merged into segments) per item
  python probe2.py embed --model b16    # embed 1 fps frames (b16 | so400m | pe)
  python probe2.py caption           # local VLM caption per segment (long; guarded, resumable)
  python probe2.py vlembed           # Qwen3-VL-Embedding over segment frames (multi-frame)
  python probe2.py analyze           # local LLM: query type, caption rewrite, visual parts
  python probe2.py audio             # CLAP embeddings of 5 s audio windows (streamed from the NAS)
  python probe2.py soundq            # local LLM: what each query would sound like
  python probe2.py search2           # all producers + fusions -> runs.json (top 100 kept)
  python probe2.py report2           # variants as rows, set A (tune) vs set B (held out)
  python probe2.py rerank            # Qwen3-VL-Reranker over the top 20 of a few lists (run after search2)
  python probe2.py review            # YOU, in your own terminal: y/n on disputed clips in mpv (user_verdicts.json)
  python probe2.py viewer            # docs/private/probe/viewer.html: browse every result, thumbnails, verdicts

Media, frames, captions and subtitle text stay on this machine.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

import probe
from probe import DATA, PRIVATE, RAW_SIZE, items, queries

SCENE_THRESHOLD = 0.3
MIN_SEG_S, MAX_SEG_S = 3.0, 12.0  # shots merged/split into segments in this range


# --------------------------------------------------------------------------- decode (1 fps + cuts)

def raw1(it_id: str) -> tuple[Path, Path, Path]:
    return DATA / f"raw1-{it_id}.u8", DATA / f"raw1-{it_id}.json", DATA / f"cuts-{it_id}.txt"


def cmd_decode(args) -> int:
    for it in items():
        out, meta, cuts = raw1(it["id"])
        if meta.exists():
            print(f"{it['id']}: already decoded")
            continue
        frame_bytes = RAW_SIZE * RAW_SIZE * 3
        est = int(probe.duration(it["path"])) + 1
        fc = (f"[0:v]split=2[a][b];[a]fps=1,scale={RAW_SIZE}:{RAW_SIZE}:flags=bicubic[f];"
              f"[b]scale=160:90,select='gt(scene\\,{SCENE_THRESHOLD})',"
              f"metadata=print:file={cuts.name}[s]")
        ok = False
        for hw in (["-hwaccel", "cuda"], []):
            cmd = ["ffmpeg", "-v", "error", "-y", *hw, "-i", str(it["path"]), "-an", "-sn",
                   "-filter_complex", fc, "-map", "[f]", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                   "-map", "[s]", "-f", "null", "-"]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, cwd=DATA)
            n = 0
            t0 = time.time()
            with open(out, "wb") as f:
                while chunk := proc.stdout.read(frame_bytes):
                    if len(chunk) < frame_bytes:
                        break
                    f.write(chunk)
                    n += 1
                    if n % 600 == 0:
                        print(f"  {it['id']}: {n}/{est} s decoded, {n / (time.time() - t0):.1f}x realtime",
                              flush=True)
            if proc.wait() == 0 and n > 0:
                ok = True
                break
            print(f"  {it['id']}: decode failed with {hw or 'software'}; retrying", flush=True)
        if not ok:
            sys.exit(f"could not decode {it['id']}")
        meta.write_text(json.dumps({"n": n, "every_s": 1.0}))
        print(f"{it['id']}: {n} frames at 1 fps, {len(read_cuts(it['id']))} cuts")
    return 0


def read_cuts(it_id: str) -> list[float]:
    ts = []
    for line in raw1(it_id)[2].read_text(encoding="utf-8", errors="replace").splitlines():
        if "pts_time:" in line:
            ts.append(float(line.split("pts_time:")[1].split()[0]))
    return ts


def frames1(it_id: str) -> np.ndarray:
    out, meta, _ = raw1(it_id)
    n = json.loads(meta.read_text())["n"]
    return np.memmap(out, dtype=np.uint8, mode="r", shape=(n, RAW_SIZE, RAW_SIZE, 3))


# --------------------------------------------------------------------------- segments

def segments(it_id: str) -> list[tuple[float, float]]:
    """Shot cuts -> segments of MIN_SEG_S..MAX_SEG_S (short shots merged, long ones split)."""
    path = DATA / f"segs-{it_id}.json"
    if path.exists():
        return [tuple(x) for x in json.loads(path.read_text())]
    n = json.loads(raw1(it_id)[1].read_text())["n"]
    bounds = [0.0] + sorted(c for c in read_cuts(it_id) if 0 < c < n) + [float(n)]
    merged, cur = [], None
    for a, b in zip(bounds, bounds[1:]):
        cur = [a, b] if cur is None else [cur[0], b]
        if cur[1] - cur[0] >= MIN_SEG_S:
            merged.append(cur)
            cur = None
    if cur:
        if merged:
            merged[-1][1] = cur[1]
        else:
            merged.append(cur)
    segs = []
    for a, b in merged:
        k = max(1, math.ceil((b - a) / MAX_SEG_S))
        segs += [(round(a + i * (b - a) / k, 2), round(a + (i + 1) * (b - a) / k, 2)) for i in range(k)]
    path.write_text(json.dumps(segs))
    return segs


def seg_frames(seg: tuple[float, float], n: int, k: int) -> list[int]:
    """Up to k 1-fps frame indices spread evenly inside the segment."""
    lo, hi = int(math.floor(seg[0])), max(int(math.floor(seg[0])) + 1, int(math.ceil(seg[1])))
    idx = list(range(lo, min(hi, n)))
    if len(idx) <= k:
        return idx or [min(lo, n - 1)]
    return [idx[round(i * (len(idx) - 1) / (k - 1))] for i in range(k)] if k > 1 else [idx[len(idx) // 2]]


def aspect(it: dict) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(it["path"])],
                         capture_output=True, text=True, check=True).stdout
    w, h = (int(x) for x in out.strip().split(",")[:2])
    return w / h


def unsquash(frame: np.ndarray, ar: float, width: int = 448):
    """Cached frames are squashed to a square; restore the item's aspect for VLM input."""
    from PIL import Image
    return Image.fromarray(np.asarray(frame)).resize((width, int(round(width / ar / 2)) * 2), Image.BICUBIC)


def cmd_shots(_args) -> int:
    for it in items():
        segs = segments(it["id"])
        lens = [b - a for a, b in segs]
        print(f"{it['id']}: {len(read_cuts(it['id']))} cuts -> {len(segs)} segments, "
              f"median {np.median(lens):.1f}s")
    return 0


# --------------------------------------------------------------------------- image encoders (1 fps)

OPENCLIP = {"pe": ("PE-Core-L-14-336", "meta")}


class ImageEncoder:
    """One interface over SigLIP 2 (transformers) and PE-Core (open_clip)."""

    def __init__(self, name: str, dev: str | None = None):
        import torch
        self.torch, self.name = torch, name
        self.dev = dev or probe.device()
        if name in OPENCLIP:
            import open_clip
            arch, tag = OPENCLIP[name]
            self.model, _, self.pre = open_clip.create_model_and_transforms(arch, pretrained=tag)
            self.model = self.model.to(self.dev).eval()
            if self.dev == "cuda":
                self.model = self.model.half()
            self.tok = open_clip.get_tokenizer(arch)
        else:
            from transformers import AutoModel, AutoProcessor
            dtype = torch.float16 if self.dev == "cuda" else torch.float32
            self.model = AutoModel.from_pretrained(probe.IMAGE_MODELS[name], dtype=dtype).to(self.dev).eval()
            self.proc = AutoProcessor.from_pretrained(probe.IMAGE_MODELS[name])

    def images(self, frames: list) -> np.ndarray:
        torch = self.torch
        with torch.no_grad():
            if self.name in OPENCLIP:
                from PIL import Image
                x = torch.stack([self.pre(Image.fromarray(np.asarray(f))) for f in frames]).to(self.dev)
                e = self.model.encode_image(x.half() if self.dev == "cuda" else x)
            else:
                x = self.proc(images=list(frames), return_tensors="pt").to(self.dev)
                pv = x["pixel_values"]
                e = probe.as_tensor(self.model.get_image_features(pixel_values=pv.half() if self.dev == "cuda" else pv))
        return torch.nn.functional.normalize(e.float(), dim=-1).cpu().numpy()

    def texts(self, texts: list[str]) -> np.ndarray:
        torch = self.torch
        with torch.no_grad():
            if self.name in OPENCLIP:
                e = self.model.encode_text(self.tok(texts).to(self.dev))
            else:
                x = self.proc(text=[t.lower() for t in texts], padding="max_length", max_length=64,
                              truncation=True, return_tensors="pt").to(self.dev)
                e = probe.as_tensor(self.model.get_text_features(**x))
        return torch.nn.functional.normalize(e.float(), dim=-1).cpu().numpy()


def cmd_embed(args) -> int:
    enc = ImageEncoder(args.model)
    for it in items():
        out = DATA / f"frames1-{args.model}-{it['id']}.npy"
        if out.exists():
            print(f"{it['id']}: done")
            continue
        fr = frames1(it["id"])
        embs = [enc.images([fr[j] for j in range(i, min(i + args.batch, len(fr)))])
                for i in range(0, len(fr), args.batch)]
        np.save(out, np.concatenate(embs).astype(np.float16))
        print(f"{it['id']}: embedded {len(fr)} frames (1 fps) with {args.model}", flush=True)
    return 0


# --------------------------------------------------------------------------- captions (local VLM)

CAPTION_PROMPT = ("These are {n} frames, in order, from one short segment of a film or TV episode. "
                  "Describe the segment for a video search index in 2-3 plain sentences: the people "
                  "(appearance and clothing, not names), what they are doing, notable objects, the "
                  "setting, lighting or time of day, and any visible text. Be literal and specific.")


def load_vlm():
    import os
    os.environ.setdefault("USE_HUB_KERNELS", "NO")
    import torch
    from transformers import AutoProcessor, BitsAndBytesConfig, Qwen3VLForConditionalGeneration
    model = Qwen3VLForConditionalGeneration.from_pretrained(
        probe.VLMS["4b"], device_map="cuda", use_kernels=False, quantization_config=BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)).eval()
    proc = AutoProcessor.from_pretrained(probe.VLMS["4b"])
    proc.tokenizer.padding_side = "left"
    return model, proc


def generate(model, proc, convs: list, max_new: int) -> list[str]:
    import torch
    inputs = proc.apply_chat_template(convs, tokenize=True, add_generation_prompt=True, return_dict=True,
                                      padding=True, return_tensors="pt").to(model.device)
    with torch.no_grad():
        out = model.generate(**inputs, max_new_tokens=max_new, do_sample=False)
    return proc.batch_decode(out[:, inputs["input_ids"].shape[1]:], skip_special_tokens=True)


MIN_FREE_RAM_GB = 4.0


def guard(args, t0) -> str:
    import psutil
    temp, mem = probe.gpu_state()
    if temp >= args.max_temp or mem >= args.max_mem:
        return f"GPU {temp} C / {mem} MiB over the limit"
    free_gb = psutil.virtual_memory().available / 2**30
    if free_gb < MIN_FREE_RAM_GB:
        return f"system RAM low ({free_gb:.1f} GB free)"
    if time.time() - t0 > args.max_minutes * 60:
        return f"time limit {args.max_minutes} min"
    return ""


def cmd_caption(args) -> int:
    model, proc = load_vlm()
    t0, done, stop = time.time(), 0, ""
    for it in items():
        out = DATA / f"captions-{it['id']}.json"
        caps = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
        segs, fr, ar = segments(it["id"]), frames1(it["id"]), aspect(it)
        for i in range(len(caps), len(segs), args.batch):
            if stop := guard(args, t0):
                break
            batch = segs[i:i + args.batch]
            convs = []
            for seg in batch:
                imgs = [unsquash(fr[j], ar) for j in seg_frames(seg, len(fr), args.frames)]
                convs.append([{"role": "user", "content": [*({"type": "image", "image": im} for im in imgs),
                                                           {"type": "text", "text": CAPTION_PROMPT.format(n=len(imgs))}]}])
            texts = generate(model, proc, convs, 96)
            caps += [{"start": a, "end": b, "text": t.strip()} for (a, b), t in zip(batch, texts)]
            done += len(batch)
            out.write_text(json.dumps(caps), encoding="utf-8")
            if (i // args.batch) % 10 == 0:
                print(f"  {it['id']}: {len(caps)}/{len(segs)} segments; {(time.time() - t0) / done:.2f}s/segment",
                      flush=True)
        if stop:
            break
        print(f"{it['id']}: {len(caps)}/{len(segs)} captioned", flush=True)
    print(f"{'STOPPED: ' + stop + '. ' if stop else ''}captioned {done} segments in {time.time() - t0:.0f}s. "
          "Rerun to resume.")
    return 0


# --------------------------------------------------------------------------- multi-frame embedding

VL_EMB = "Qwen/Qwen3-VL-Embedding-2B"
VL_QUERY_INSTRUCTION = "Retrieve the video segment that matches the description."


VL_FRAMES, VL_FRAME_PX = 4, 336


def load_vlemb():
    import os
    os.environ.setdefault("USE_HUB_KERNELS", "NO")  # hub kernels need Triton, absent on Windows
    import torch
    from huggingface_hub import hf_hub_download
    sys.path.insert(0, str(Path(hf_hub_download(VL_EMB, "scripts/qwen3_vl_embedding.py")).parent))
    from qwen3_vl_embedding import Qwen3VLEmbedder
    # Its defaults resample a frame list to 64 frames and let each grow to ~786k px; pin both to what we pass.
    px = VL_FRAME_PX * VL_FRAME_PX
    return Qwen3VLEmbedder(VL_EMB, dtype=torch.bfloat16, num_frames=VL_FRAMES, max_frames=VL_FRAMES,
                           max_pixels=px, total_pixels=VL_FRAMES * px)


def vl_vecs(emb, inputs: list[dict]) -> np.ndarray:
    out = emb.process(inputs)
    out = out[0] if isinstance(out, tuple) else out
    return out.float().cpu().numpy() if hasattr(out, "cpu") else np.asarray(out, dtype=np.float32)


def cmd_vlembed(args) -> int:
    emb = load_vlemb()
    t0, stop = time.time(), ""
    for it in items():
        out = DATA / f"vlemb-{it['id']}.npy"
        if out.exists():
            continue
        segs, fr, ar = segments(it["id"]), frames1(it["id"]), aspect(it)
        part = DATA / f"vlemb-{it['id']}.part.npy"
        vecs = list(np.load(part)) if part.exists() else []
        for i in range(len(vecs), len(segs), args.batch):
            if stop := guard(args, t0):
                break
            batch = [{"video": [unsquash(fr[j], ar, VL_FRAME_PX) for j in seg_frames(s, len(fr), VL_FRAMES)]}
                     for s in segs[i:i + args.batch]]
            vecs += list(vl_vecs(emb, batch))
            if (i // args.batch) % 20 == 0:
                np.save(part, np.stack(vecs).astype(np.float16))
                print(f"  {it['id']}: {len(vecs)}/{len(segs)}", flush=True)
        np.save(part, np.stack(vecs).astype(np.float16))
        if stop:
            break
        part.replace(out)
        print(f"{it['id']}: {len(vecs)} segment embeddings", flush=True)
    print(f"{'STOPPED: ' + stop + '. ' if stop else ''}{time.time() - t0:.0f}s. Rerun to resume.")
    return 0


# --------------------------------------------------------------------------- audio (CLAP)

CLAP_MODEL = "laion/larger_clap_general"
CLAP_SR, CLAP_WIN_S, CLAP_HOP_S = 48000, 5.0, 2.5
SOUND_PROMPT = """A user typed this query to find a moment in a film or TV episode:

"{query}"

In at most 12 words, describe what that moment would SOUND like (noises, music, voices; not visuals).
If it has no distinctive sound, reply exactly: NONE"""


def load_clap():
    import torch
    from transformers import ClapModel, ClapProcessor
    model = ClapModel.from_pretrained(CLAP_MODEL).to(probe.device()).eval()
    return model, ClapProcessor.from_pretrained(CLAP_MODEL), torch


def cmd_audio(args) -> int:
    """Stream each item's audio (mono 48 kHz) from the NAS and embed 5 s windows every 2.5 s."""
    model, proc, torch = load_clap()
    hop = int(CLAP_SR * CLAP_HOP_S)
    for it in items():
        out = DATA / f"clap-{it['id']}.npy"
        if out.exists():
            continue
        t0 = time.time()
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(it["path"]), "-vn", "-ac", "1", "-ar", str(CLAP_SR),
                              "-f", "f32le", "-"], stdout=subprocess.PIPE)
        prev, wins, vecs = np.zeros(hop, np.float32), [], []

        def flush():
            if not wins:
                return
            inp = proc(audio=wins, sampling_rate=CLAP_SR, return_tensors="pt").to(probe.device())
            with torch.no_grad():
                v = model.get_audio_features(**inp)
            v = v.pooler_output if hasattr(v, "pooler_output") else v
            vecs.append(torch.nn.functional.normalize(v, dim=-1).float().cpu().numpy())
            wins.clear()

        while True:
            buf = p.stdout.read(hop * 4)
            if not buf:
                break
            cur = np.frombuffer(buf, np.float32)
            if len(cur) < hop:
                cur = np.pad(cur, (0, hop - len(cur)))
            wins.append(np.concatenate([prev, cur]))
            prev = cur
            if len(wins) == 64:
                flush()
        flush()
        p.wait()
        E = np.concatenate(vecs)
        np.save(out, E.astype(np.float16))
        print(f"{it['id']}: {len(E)} audio windows in {time.time() - t0:.0f}s", flush=True)
    return 0


def clap_text(texts: list[str]) -> np.ndarray:
    model, proc, torch = load_clap()
    inp = proc(text=texts, return_tensors="pt", padding=True).to(probe.device())
    with torch.no_grad():
        v = model.get_text_features(**inp)
    v = v.pooler_output if hasattr(v, "pooler_output") else v
    out = torch.nn.functional.normalize(v, dim=-1).float().cpu().numpy()
    del model
    return out


def cmd_soundq(_args) -> int:
    model, proc = load_vlm()
    qs = queries()
    replies = []
    for i in range(0, len(qs), 8):
        batch = qs[i:i + 8]
        replies += generate(model, proc, [[{"role": "user", "content": [
            {"type": "text", "text": SOUND_PROMPT.format(query=q["text"])}]}] for q in batch], 40)
    res = {q["id"]: (None if "NONE" in r.upper() else r.strip().strip('"')) for q, r in zip(qs, replies)}
    (PRIVATE / "qsound.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(f"sound rewrites: {sum(v is not None for v in res.values())}/{len(res)} queries have a distinctive sound")
    return 0


# --------------------------------------------------------------------------- query analysis (local LLM)

ANALYZE_PROMPT = """A user typed this query to find a moment in a film or TV episode:

"{query}"

Return JSON only, with these keys:
- "type": "dialogue" if it is mainly a spoken line, "visual" if it describes what is seen, "both" if it needs both.
- "caption": the query rewritten as one short literal image caption (what a single frame would show), no names.
- "parts": 1 to 3 short visual phrases, each something visible on its own (split composite scenes)."""


def cmd_analyze(_args) -> int:
    model, proc = load_vlm()
    out = PRIVATE / "qanalysis.json"
    res = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    qs = [q for q in queries() if q["id"] not in res]
    for i in range(0, len(qs), 8):
        batch = qs[i:i + 8]
        replies = generate(model, proc, [[{"role": "user", "content": [
            {"type": "text", "text": ANALYZE_PROMPT.format(query=q["text"])}]}] for q in batch], 160)
        for q, r in zip(batch, replies):
            m = re.search(r"\{.*\}", r, re.S)
            try:
                a = json.loads(m.group(0)) if m else {}
            except json.JSONDecodeError:
                a = {}
            res[q["id"]] = {"type": a.get("type") if a.get("type") in ("dialogue", "visual", "both") else "both",
                            "caption": a.get("caption") or q["text"],
                            "parts": [p for p in (a.get("parts") or []) if isinstance(p, str)][:3] or [q["text"]]}
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    types = collections.Counter(v["type"] for v in res.values())
    print(f"analysed {len(res)} queries: {dict(types)}")
    return 0


# --------------------------------------------------------------------------- search (all producers)

def scan(qv: np.ndarray, E: np.ndarray, meta: list[tuple], k: int = 400) -> list[tuple]:
    """Cosine scan. Returns per query (cands, mu, sd) with cands = (score, item, t, end)."""
    sims = qv @ E.T
    out = []
    for qi in range(len(qv)):
        s = sims[qi]
        top = np.argpartition(-s, min(k, len(s) - 1))[:k]
        top = top[np.argsort(-s[top])]
        out.append(([(float(s[j]), *meta[j]) for j in top], float(s.mean()), float(s.std() + 1e-6)))
    return out


WINDOWS = (3, 5)  # seconds of consecutive 1-fps frames averaged per position


def scan_win(qv: np.ndarray, E: np.ndarray, meta: list[tuple], w: int, k: int = 400) -> list[tuple]:
    """Like scan, but each frame's score is the mean over a w-second window centred on it (per item)."""
    sims = qv @ E.T
    items_col = [m[0] for m in meta]
    bounds = [0] + [j for j in range(1, len(meta)) if items_col[j] != items_col[j - 1]] + [len(meta)]
    kern = np.ones(w, dtype=np.float32) / w
    sm = np.empty_like(sims)
    for a, b in zip(bounds, bounds[1:]):
        for qi in range(len(qv)):
            row = np.pad(sims[qi, a:b], (w // 2, w // 2), mode="edge")
            sm[qi, a:b] = np.convolve(row, kern, mode="valid")
    out = []
    for qi in range(len(qv)):
        s = sm[qi]
        top = np.argpartition(-s, min(k, len(s) - 1))[:k]
        top = top[np.argsort(-s[top])]
        out.append(([(float(s[j]), *meta[j]) for j in top], float(s.mean()), float(s.std() + 1e-6)))
    return out


def frame_units(prefix: str, model: str) -> tuple[np.ndarray, list[tuple]] | None:
    """prefix 'frames' = 2 s sampling, 'frames1' = 1 fps."""
    every = probe.FRAME_EVERY_S if prefix == "frames" else 1.0
    Es, meta = [], []
    for it in items():
        p = DATA / f"{prefix}-{model}-{it['id']}.npy"
        if not p.exists():
            return None
        e = np.load(p).astype(np.float32)
        Es.append(e)
        meta += [(it["id"], j * every, None) for j in range(len(e))]
    return np.concatenate(Es), meta


def seg_mean_units(model: str) -> tuple[np.ndarray, list[tuple]] | None:
    Es, meta = [], []
    for it in items():
        p = DATA / f"frames1-{model}-{it['id']}.npy"
        if not p.exists():
            return None
        e = np.load(p).astype(np.float32)
        for a, b in segments(it["id"]):
            idx = list(range(int(a), max(int(a) + 1, int(math.ceil(b)))))
            v = e[[min(j, len(e) - 1) for j in idx]].mean(0)
            Es.append(v / (np.linalg.norm(v) + 1e-9))
            meta.append((it["id"], a, b))
    return np.stack(Es), meta


def text_units(kind: str) -> tuple[list[str], list[tuple]] | None:
    texts, meta = [], []
    for it in items():
        if kind == "subs":
            rows = json.loads((DATA / f"subs-{it['id']}.json").read_text(encoding="utf-8"))
        elif kind == "cues":
            rows = probe.parse_srt(it["subs_path"])
        else:
            p = DATA / f"captions-{it['id']}.json"
            if not p.exists():
                return None
            rows = json.loads(p.read_text(encoding="utf-8"))
            if len(rows) < len(segments(it["id"])):
                return None
        texts += [r["text"] for r in rows]
        meta += [(it["id"], r["start"], r["end"]) for r in rows]
    return texts, meta


def bm25_scan(qtexts: list[str], texts: list[str], meta: list[tuple]) -> list[tuple]:
    from rank_bm25 import BM25Okapi
    bm = BM25Okapi([probe.tokens(t) or ["_"] for t in texts])
    out = []
    for q in qtexts:
        s = bm.get_scores(probe.tokens(q))
        top = [j for j in np.argsort(-s)[:400] if s[j] > 0]
        out.append(([(float(s[j]), *meta[j]) for j in top], float(s.mean()), float(s.std() + 1e-6)))
    return out


def title_of(it: dict) -> str:
    """Title from the item's folder name (private, read at runtime), e.g. 'Some Film (1999)' -> 'some film'."""
    folder = Path(it["file"]).parts[1]
    return " ".join(probe.tokens(re.sub(r"\(\d{4}\)", "", folder)) or [folder.lower()])


def titled_item(qtext: str) -> str | None:
    qt = " ".join(probe.tokens(qtext))
    hits = [it["id"] for it in items() if title_of(it) and title_of(it) in qt]
    return hits[0] if len(hits) == 1 else None


def nms_deep(cands: list[tuple], k: int) -> list[dict]:
    return probe.nms(cands, k=k)


def fuse_rrf(lists: dict[str, list[dict]], weights: dict[str, float], k: int = 60) -> list[tuple]:
    score, when = collections.defaultdict(float), {}
    for name, lst in lists.items():
        w = weights.get(name, 0)
        if not w:
            continue
        for rank, r in enumerate(lst):
            key = (r["item"], int(r["t"] // probe.NMS_S))
            score[key] += w / (k + rank + 1)
            if key not in when or rank < when[key][0]:
                when[key] = (rank, r["t"], r.get("end"))
    return [(s, key[0], when[key][1], when[key][2]) for key, s in score.items()]


def fuse_maxz(raw: dict[str, tuple], names: list[str]) -> list[tuple]:
    best = {}
    for name in names:
        if name not in raw:
            continue
        cands, mu, sd = raw[name]
        for s, item, t, end in cands:
            key = (item, int(t // probe.NMS_S))
            z = (s - mu) / sd
            if key not in best or z > best[key][0]:
                best[key] = (z, item, t, end)
    return list(best.values())


def cmd_search2(args) -> int:
    from sentence_transformers import SentenceTransformer
    qs = queries()
    qtexts = [q["text"] for q in qs]
    qa = json.loads((PRIVATE / "qanalysis.json").read_text(encoding="utf-8")) \
        if (PRIVATE / "qanalysis.json").exists() else {}
    raw: dict[str, list[tuple]] = {}  # producer -> per query (cands, mu, sd)

    # frame producers
    for model in ("b16", "so400m", "pe"):
        units = {p: frame_units(p, model) for p in ("frames", "frames1")}
        seg = seg_mean_units(model) if units["frames1"] else None
        if not any(units.values()):
            continue
        enc = ImageEncoder(model)
        qv = enc.texts(qtexts)
        for p, u in units.items():
            if u:
                raw[f"{'f2' if p == 'frames' else 'f1'}-{model}"] = scan(qv, *u)
        if seg:
            raw[f"seg-{model}"] = scan(qv, *seg)
        if units["frames1"]:
            for w in WINDOWS:
                raw[f"f1-{model}-win{w}"] = scan_win(qv, *units["frames1"], w)
        if qa and units["frames1"]:
            E, meta = units["frames1"]
            raw[f"f1-{model}-cap"] = scan(enc.texts([qa[q["id"]]["caption"] for q in qs]), E, meta)
            # composite: frame score = mean over the query's parts
            per = []
            for q in qs:
                pv = enc.texts(qa[q["id"]]["parts"])
                per.append(scan(pv.mean(0, keepdims=True) / np.linalg.norm(pv.mean(0)), E, meta)[0])
            raw[f"f1-{model}-parts"] = per
        del enc
        import torch
        torch.cuda.empty_cache()

    # text producers
    bge = SentenceTransformer(probe.TEXT_MODEL, device=probe.device())
    qd = bge.encode([probe.TEXT_QUERY_PREFIX + t for t in qtexts], normalize_embeddings=True)
    for kind in ("subs", "cues", "caps"):
        tu = text_units(kind)
        if not tu:
            continue
        texts, meta = tu
        raw[f"{kind}-bm25"] = bm25_scan(qtexts, texts, meta)
        if kind != "cues":
            cache = DATA / f"bge-{kind}{probe.SFX}.npy"
            if cache.exists() and len(np.load(cache)) == len(texts):
                E = np.load(cache).astype(np.float32)
            else:
                E = bge.encode(texts, normalize_embeddings=True, batch_size=64)
                np.save(cache, E.astype(np.float16))
            raw[f"{kind}-dense"] = scan(qd, E, meta)
    if qa and "caps-bm25" in raw:
        texts, meta = text_units("caps")
        raw["caps-dense-cap"] = scan(bge.encode([probe.TEXT_QUERY_PREFIX + qa[q["id"]]["caption"] for q in qs],
                                                normalize_embeddings=True), np.load(DATA / f"bge-caps{probe.SFX}.npy").astype(np.float32), meta)

    # multi-frame embedding
    if all((DATA / f"vlemb-{it['id']}.npy").exists() for it in items()):
        E = np.concatenate([np.load(DATA / f"vlemb-{it['id']}.npy").astype(np.float32) for it in items()])
        E /= np.linalg.norm(E, axis=1, keepdims=True)
        meta = [(it["id"], a, b) for it in items() for a, b in segments(it["id"])]
        emb = load_vlemb()
        qv = vl_vecs(emb, [{"text": t, "instruction": VL_QUERY_INSTRUCTION} for t in qtexts])
        qv /= np.linalg.norm(qv, axis=1, keepdims=True)
        raw["vlemb"] = scan(qv, E, meta)
        del emb

    # audio (CLAP)
    if all((DATA / f"clap-{it['id']}.npy").exists() for it in items()):
        E = np.concatenate([np.load(DATA / f"clap-{it['id']}.npy").astype(np.float32) for it in items()])
        meta = [(it["id"], j * CLAP_HOP_S, j * CLAP_HOP_S + CLAP_WIN_S) for it in items()
                for j in range(len(np.load(DATA / f"clap-{it['id']}.npy")))]
        raw["clap"] = scan(clap_text(qtexts), E, meta)
        qs_path = PRIVATE / "qsound.json"
        if qs_path.exists():
            snd = json.loads(qs_path.read_text(encoding="utf-8"))
            qv = clap_text([snd.get(q["id"]) or q["text"] for q in qs])
            raw["clap-snd"] = scan(qv, E, meta)

    # per-producer top lists, then fusions
    runs: dict[str, dict] = {}
    deep: dict[str, list[list[dict]]] = {}
    for name, per in raw.items():
        deep[name] = [nms_deep(c, 200) for c, _, _ in per]
        runs[name] = {q["id"]: deep[name][qi][:args.keep] for qi, q in enumerate(qs)}
    frames_best = args.frames_best if args.frames_best in raw else ("f1-b16" if "f1-b16" in raw else "f2-b16")
    visual = [n for n in (frames_best, "caps-dense", "caps-bm25", "vlemb") if n in raw]
    dialogue = [n for n in ("subs-bm25", "subs-dense", "cues-bm25") if n in raw]
    fusions = {
        "rrf-base": {frames_best: 1, "subs-bm25": 1, "subs-dense": 1},
        "rrf-w2": {frames_best: 2, "subs-bm25": 1, "subs-dense": 1},
        "rrf-all": dict.fromkeys(visual + dialogue, 1),
        "rrf-w2+clap": {frames_best: 2, "subs-bm25": 1, "subs-dense": 1, "clap-snd": 1},
    }
    for fname, w in fusions.items():
        runs[fname] = {}
        for qi, q in enumerate(qs):
            runs[fname][q["id"]] = probe.nms(fuse_rrf({n: deep[n][qi] for n in w if n in deep}, w), k=args.keep)
    runs["maxz-all"] = {q["id"]: probe.nms(fuse_maxz({n: raw[n][qi] for n in raw}, visual + dialogue), k=args.keep)
                        for qi, q in enumerate(qs)}
    if qa:
        runs["routed"], runs["routed+title"] = {}, {}
        for qi, q in enumerate(qs):
            kind = qa[q["id"]]["type"]
            names = dialogue if kind == "dialogue" else visual if kind == "visual" else visual + dialogue
            fused = fuse_rrf({n: deep[n][qi] for n in names}, dict.fromkeys(names, 1))
            runs["routed"][q["id"]] = probe.nms(fused, k=args.keep)
            only = titled_item(q["text"])
            runs["routed+title"][q["id"]] = probe.nms([c for c in fused if only is None or c[1] == only],
                                                      k=args.keep)
    (probe.out("runs.json")).write_text(json.dumps(runs), encoding="utf-8")
    print(f"runs.json: {len(runs)} variants x {len(qs)} queries: {', '.join(runs)}")
    return 0


# --------------------------------------------------------------------------- report (variants as rows)

def cmd_report2(args) -> int:
    runs = json.loads((probe.out("runs.json")).read_text(encoding="utf-8"))
    pool = load_pool_v()
    qs = queries()
    field = args.judge

    def first_hit(v, qid):
        for rank, r in enumerate(runs[v].get(qid, [])[:args.depth], 1):
            c = probe.match(pool.get(qid, []), r)
            val = verdict_of(c, field)
            if val is True:
                return rank
            if val is None:
                return "?"
        return None

    sets = {"A (tune)": [q for q in qs if q.get("set", "A") == "A"],
            "B (held out)": [q for q in qs if q.get("set") == "B"]}
    cats = sorted({q["category"] for q in qs})
    head = ["variant"] + [f"{s} hits/{len(g)} (MRR)" for s, g in sets.items()] + ["top-1 (A+B)"] + \
           [f"{c} (A+B)" for c in cats] + ["unsettled"]
    lines = ["# Direction probe, phase 2 (private)", "",
             f"Judge: {dict(verdict='user', combined='user, else Claude, else local VLM', trusted='user, else Claude (no VLM)', claude='Claude').get(field, 'local VLM (Qwen3-VL-4B), a proxy')}; top {args.depth}. "
             "Tune on A, read B. Directional only.", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    rows = []
    for v in runs:
        r = {q["id"]: first_hit(v, q["id"]) for q in qs}
        cells = []
        for g in sets.values():
            hits = [r[q["id"]] for q in g if isinstance(r[q["id"]], int)]
            cells.append(f"{len(hits)} ({sum(1 / h for h in hits) / max(1, len(g)):.2f})")
        cells.append(f"{sum(x == 1 for x in r.values())}/{len(qs)}")
        for c in cats:
            g = [q for q in qs if q["category"] == c]
            cells.append(f"{sum(isinstance(r[q['id']], int) for q in g)}/{len(g)}")
        cells.append(str(sum(x == "?" for x in r.values())))
        b = sum(isinstance(r[q["id"]], int) for q in sets["B (held out)"])
        rows.append((b, f"| {v} | " + " | ".join(cells) + " |"))
    lines += [row for _, row in sorted(rows, key=lambda x: -x[0])]
    probe.out("report2.md" if field == "ai" else f"report2-{field}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


# --------------------------------------------------------------------------- user verdicts (separate file)

USER_VERDICTS = PRIVATE / "user_verdicts.json"  # {qid: [[item, t, bool], ...]}; never touched by background jobs


def load_user_verdicts() -> dict:
    return json.loads(USER_VERDICTS.read_text(encoding="utf-8")) if USER_VERDICTS.exists() else {}


def load_pool_v() -> dict:
    """pool.yaml with the user's verdicts (from user_verdicts.json) applied as each clip's 'verdict'."""
    pool = probe.load_yaml(probe.out("pool.yaml"))
    for qid, rows in load_user_verdicts().items():
        for item, t, v in rows:
            c = probe.match(pool.get(qid, []), {"item": item, "t": t})
            if c:
                c["verdict"] = v
    for qid, rows in (load_claude_verdicts() if CLAUDE_VERDICTS.exists() else {}).items():
        for item, t, v in rows:
            c = probe.match(pool.get(qid, []), {"item": item, "t": t})
            if c:
                c["claude"] = v
    return pool


def verdict_of(c: dict | None, judge: str):
    if not c:
        return None
    if judge == "trusted":  # human or Claude; never the local AI judge
        return c.get("verdict") if c.get("verdict") is not None else c.get("claude")
    if judge == "combined":
        for k in ("verdict", "claude", "ai"):
            if c.get(k) is not None:
                return c[k]
        return None
    return c.get(judge)


# --------------------------------------------------------------------------- known-positive scoring

def known_positives(pool: dict) -> dict[str, list[dict]]:
    """Clips known correct: the user's yes, else the AI's yes (the user's no overrides the AI)."""
    return {qid: [c for c in clips if verdict_of(c, "combined") is True] for qid, clips in pool.items()}


def kp_rank(results: list[dict], pos: list[dict], depth: int) -> int | None:
    for rank, r in enumerate(results[:depth], 1):
        if any(c["item"] == r["item"] and abs(c["t"] - r["t"]) < probe.POOL_MERGE_S for c in pos):
            return rank
    return None


def cmd_kpeval(args) -> int:
    """Score every variant by where it ranks the known-correct clips (top 10 and top 100); prints counts only."""
    runs = json.loads((probe.out("runs.json")).read_text(encoding="utf-8"))
    pool = load_pool_v()
    pos = known_positives(pool)
    qs = [q for q in queries() if pos.get(q["id"])]
    if args.category:
        qs = [q for q in qs if q["category"] in args.category.split(",")]
    variants = [v for v in runs if not args.only or any(v.startswith(p) for p in args.only.split(","))]
    head = f"{len(qs)} queries with known positives" + (f" ({args.category})" if args.category else "")
    lines = [f"## Known-positive scoring: {head}", "",
             "| variant | R@1 | R@10 | R@100 | MRR@100 | median rank (found) |", "|---|---|---|---|---|---|"]
    rows = []
    for v in variants:
        rk = [kp_rank(runs[v].get(q["id"], []), pos[q["id"]], 100) for q in qs]
        found = sorted(r for r in rk if r)
        rows.append((sum(1 / r for r in found) / max(1, len(qs)),
                     f"| {v} | {sum(r == 1 for r in found)} | {sum(r <= 10 for r in found)} | {len(found)} | "
                     f"{sum(1 / r for r in found) / max(1, len(qs)):.2f} | {found[len(found) // 2] if found else '-'} |"))
    lines += [r for _, r in sorted(rows, key=lambda x: -x[0])]
    out = "\n".join(lines)
    if args.write:
        with open(probe.out("kpeval.md"), "a", encoding="utf-8") as f:
            f.write(f"\n<!-- {time.strftime('%Y-%m-%d %H:%M')} -->\n{out}\n")
    print(out)
    return 0


# --------------------------------------------------------------------------- Claude as judge (experiments only)
# User decision 2026-12-22 (plan.md): Claude may view contact sheets + subtitle lines of clips that decide a
# result. Product indexing/querying stays fully local.

CLAUDE_VERDICTS = PRIVATE / "claude_verdicts.json"  # {qid: [[item, t, bool], ...]}
SHEET_DIR = DATA / "claude-judge"


def load_claude_verdicts() -> dict:
    return json.loads(CLAUDE_VERDICTS.read_text(encoding="utf-8")) if CLAUDE_VERDICTS.exists() else {}


def cmd_sheets(args) -> int:
    """Write contact sheets (6 frames, timestamps) for clips needing a verdict; print query + subtitle lines."""
    from PIL import ImageDraw
    runs = json.loads((probe.out("runs.json")).read_text(encoding="utf-8"))
    pool = load_pool_v()
    qs = queries()
    qmap = {q["id"]: q for q in qs}
    its = {it["id"]: it for it in items()}
    calib = args.source == "calib"
    if calib:  # clips the user judged, to calibrate Claude against the user (user verdicts not shown)
        todo = [(q, i) for q, cl in pool.items() for i, c in enumerate(cl)
                if c.get("verdict") is not None and c.get("claude") is None]
    elif args.source == "review":
        todo = [(q, i) for q, i, _ in review_list(runs, pool, qs)]
    else:  # first unsettled clip above the first known hit, per variant prefix (args.only) and query
        todo = []
        for v in [v for v in runs if not args.only or any(v.startswith(p) for p in args.only.split(","))]:
            for q in qs:
                for r in runs[v].get(q["id"], [])[:args.depth]:
                    c = probe.match(pool.get(q["id"], []), r)
                    if c is None:
                        break
                    val = verdict_of(c, "trusted")
                    if val is True:
                        break
                    if val is None:
                        todo.append((q["id"], pool[q["id"]].index(c)))
    seen, uniq = set(), []
    for q, i in todo:
        c = pool[q][i]
        if (q, i) not in seen and (calib or verdict_of(c, "trusted") is None):
            seen.add((q, i))
            uniq.append((q, i))
    uniq = uniq[:args.limit]
    SHEET_DIR.mkdir(exist_ok=True)
    for f in SHEET_DIR.glob("*.jpg"):
        f.unlink()
    index = []
    fr = {k: frames1(k) for k in its}
    ar = {k: aspect(it) for k, it in its.items()}
    cues = {k: probe.parse_srt(it["subs_path"]) for k, it in its.items()}
    from PIL import Image
    for n, (q, i) in enumerate(uniq, 1):
        c = pool[q][i]
        lo, hi = max(0.0, c["t"] - probe.JUDGE_LEAD_S), c.get("end", c["t"] + probe.JUDGE_AFTER_S)
        secs = seg_frames((lo, hi), len(fr[c["item"]]), 6)
        tiles = [unsquash(fr[c["item"]][j], ar[c["item"]], 320) for j in secs]
        th = tiles[0].height
        sheet = Image.new("RGB", (960, th * 2), "black")
        for k, (im, s) in enumerate(zip(tiles, secs)):
            d = ImageDraw.Draw(im)
            d.rectangle([0, 0, 52, 14], fill="black")
            d.text((3, 1), f"{s // 60}:{s % 60:02d}", fill="white")
            sheet.paste(im, ((k % 3) * 320, (k // 3) * th))
        path = SHEET_DIR / f"{n:03d}.jpg"
        sheet.save(path, quality=80)
        subs = [x["text"] for x in cues[c["item"]] if x["end"] > lo and x["start"] < hi]
        index.append({"n": n, "qid": q, "item": c["item"], "t": c["t"]})
        print(f"#{n} {q} [{qmap[q]['category']}] target={qmap[q]['item']} clip={c['item']}@{int(lo)}-{int(hi)}s "
              f"| Q: {qmap[q]['text']} | SUBS: {' / '.join(subs) or '(none)'}")
    (SHEET_DIR / "index.json").write_text(json.dumps(index), encoding="utf-8")
    print(f"{len(index)} sheets in {SHEET_DIR}")
    return 0


def cmd_cverdict(args) -> int:
    """Record Claude's verdicts for the current sheets: --set '1:y,2:n,...'."""
    index = {e["n"]: e for e in json.loads((SHEET_DIR / "index.json").read_text(encoding="utf-8"))}
    cv = load_claude_verdicts()
    n_set = 0
    for part in args.set.split(","):
        n, v = part.strip().split(":")
        e = index[int(n)]
        rows = [r for r in cv.get(e["qid"], []) if not (r[0] == e["item"] and abs(r[1] - e["t"]) < 0.5)]
        cv[e["qid"]] = rows + [[e["item"], e["t"], v.strip().lower().startswith("y")]]
        n_set += 1
    CLAUDE_VERDICTS.write_text(json.dumps(cv, indent=1), encoding="utf-8")
    print(f"recorded {n_set}; total Claude verdicts {sum(len(v) for v in cv.values())}")
    return 0


# --------------------------------------------------------------------------- review (user, in mpv)

def review_list(runs: dict, pool: dict, qs: list[dict], depth: int = 10) -> list[tuple[str, int, str]]:
    """Disputed clips first: for queries with no AI hit, the 2 clips most variants put in their top 3.
    Then one AI 'yes' per query that has hits (the most agreed one), to check for false positives."""
    disputed, yes_checks = [], []
    for q in qs:
        clips = pool.get(q["id"], [])
        votes = collections.Counter()
        for v in runs:
            for rank, r in enumerate(runs[v].get(q["id"], [])[:depth], 1):
                c = probe.match(clips, r)
                if c:
                    votes[clips.index(c)] += 4 - rank if rank <= 3 else 0.1
        yes = [i for i, _ in votes.most_common() if clips[i].get("ai") is True]
        if yes:
            yes_checks.append((q["id"], yes[0], "AI said yes"))
        else:
            disputed += [(q["id"], i, "no AI hit; most agreed") for i, _ in votes.most_common(2)]
    return disputed + yes_checks


def cmd_review(args) -> int:
    runs = json.loads((probe.out("runs.json")).read_text(encoding="utf-8"))
    pool = load_pool_v()
    qs = queries()
    qmap = {q["id"]: q for q in qs}
    paths = {it["id"]: it["path"] for it in items()}
    uv = load_user_verdicts()
    todo = [x for x in review_list(runs, pool, qs) if pool[x[0]][x[1]].get("verdict") is None]
    if args.summary:
        return review_summary(pool)
    mpv = probe.find_mpv()
    print(f"{len(todo)} clips to review. y = the clip shows/says what the query asks, n = not, "
          "r = replay, l = replay 30 s, s = skip, q = save and quit. Resumable.\n")
    for k, (qid, i, why) in enumerate(todo, 1):
        c = pool[qid][i]
        length = args.length
        print(f"[{k}/{len(todo)}] {qid} ({why}): {qmap[qid]['text']}")
        while True:
            start = max(0.0, c["t"] - probe.JUDGE_LEAD_S)
            end = max(start + length, c.get("end", 0))
            subprocess.call([mpv, f"--start={start}", f"--end={end}", "--force-window", "--really-quiet",
                             f"--title={qid}: {qmap[qid]['text']}", f"--osd-playing-msg={qmap[qid]['text']}",
                             "--osd-duration=4000", str(paths[c["item"]])])
            ans = input("  y/n/r/l/s/q? ").strip().lower()[:1]
            if ans == "l":
                length = 30
                continue
            if ans in ("r", ""):
                continue
            break
        if ans == "q":
            break
        if ans in ("y", "n"):
            c["verdict"] = ans == "y"
            uv.setdefault(qid, []).append([c["item"], c["t"], c["verdict"]])
            USER_VERDICTS.write_text(json.dumps(uv, indent=1), encoding="utf-8")
    return review_summary(load_pool_v())


def review_summary(pool: dict) -> int:
    both = [c for cl in pool.values() for c in cl if c.get("verdict") is not None and c.get("ai") is not None]
    m = collections.Counter((c["ai"], c["verdict"]) for c in both)
    print(f"your verdicts: {sum(c.get('verdict') is not None for cl in pool.values() for c in cl)}; "
          f"vs AI on {len(both)} clips: both yes {m[(True, True)]}, both no {m[(False, False)]}, "
          f"AI no / you yes {m[(False, True)]}, AI yes / you no {m[(True, False)]}")
    return 0


# --------------------------------------------------------------------------- rerank (Qwen3-VL-Reranker)

RERANK_MODEL = "Qwen/Qwen3-VL-Reranker-2B"
RERANK_INSTRUCTION = ("Given a description of a moment in a film or TV episode, decide whether this clip "
                      "(its frames and subtitles) shows or says that moment.")


def load_reranker():
    import os
    os.environ.setdefault("USE_HUB_KERNELS", "NO")
    import torch
    from huggingface_hub import hf_hub_download
    sys.path.insert(0, str(Path(hf_hub_download(RERANK_MODEL, "scripts/qwen3_vl_reranker.py")).parent))
    from qwen3_vl_reranker import Qwen3VLReranker, sample_frames
    # the published script calls self._sample_frames, which it never defines; the module function does the job
    Qwen3VLReranker._sample_frames = staticmethod(sample_frames)
    px = VL_FRAME_PX * VL_FRAME_PX
    return Qwen3VLReranker(RERANK_MODEL, dtype=torch.bfloat16, use_kernels=False, num_frames=VL_FRAMES,
                           max_frames=VL_FRAMES, max_pixels=px, total_pixels=VL_FRAMES * px)


RERANK_SYSTEM = ('Judge whether the Document meets the requirements based on the Query and the Instruct provided. '
                 'Note that the answer can only be "yes" or "no".')


def rerank_scores(rr, query: str, docs: list[dict]) -> list[float]:
    """Score (query, document) pairs with the reranker's own prompt and yes-no head. Frames go in as images:
    the script's video path breaks in this transformers version (rope index error)."""
    import torch
    out = []
    for d in docs:
        msgs = [{"role": "system", "content": [{"type": "text", "text": RERANK_SYSTEM}]},
                {"role": "user", "content": [
                    {"type": "text", "text": "<Instruct>: " + RERANK_INSTRUCTION},
                    {"type": "text", "text": "<Query>:"}, {"type": "text", "text": query},
                    {"type": "text", "text": "\n<Document>:"},
                    *({"type": "image", "image": im} for im in d["frames"]),
                    {"type": "text", "text": d["text"]}]}]
        inputs = rr.processor.apply_chat_template(msgs, tokenize=True, add_generation_prompt=True,
                                                  return_dict=True, return_tensors="pt").to(rr.model.device)
        with torch.no_grad():
            h = rr.model(**inputs).last_hidden_state[:, -1]
            out.append(float(torch.sigmoid(rr.score_linear(h)).squeeze()))
        del inputs, h
    return out


UNION_SOURCES = ("f1-b16", "f1-so400m", "seg-pe", "vlemb", "caps-dense", "subs-bm25", "subs-dense")
UNION_TOP = 15
RERANK_SPECS = (  # name, base list ("union" = merged candidates), depth, frames per candidate
    ("rerank-rrf-w2", "rrf-w2", 20, 4),
    ("rerank8-rrf-w2", "rrf-w2", 20, 8),
    ("rerank-union", "union", 200, 4),
)
RERANK_CACHE = DATA / "rerank-cache.json"


def union_list(runs: dict, qid: str) -> list[dict]:
    """Top UNION_TOP of each source, merged by RRF (equal weights) and temporal NMS."""
    lists = {n: runs[n][qid][:UNION_TOP] for n in UNION_SOURCES if n in runs}
    return probe.nms(fuse_rrf(lists, dict.fromkeys(lists, 1)), k=200)


def top_items(cands: list[dict], n: int = 2) -> list[str]:
    score = collections.Counter()
    for r in cands:
        score[r["item"]] += r["score"]
    return [i for i, _ in score.most_common(n)]


def cmd_rerank(args) -> int:
    runs = json.loads((probe.out("runs.json")).read_text(encoding="utf-8"))
    qs = queries()
    its = {it["id"]: it for it in items()}
    fr = {k: frames1(k) for k in its}
    ar = {k: aspect(it) for k, it in its.items()}
    cues = {k: probe.parse_srt(it["subs_path"]) for k, it in its.items()}
    cache = json.loads(RERANK_CACHE.read_text()) if RERANK_CACHE.exists() else {}
    rr = None
    t0, stop, times, new = time.time(), "", [], 0

    def doc(r: dict, k: int) -> dict:
        lo, hi = r["t"] - probe.JUDGE_LEAD_S, probe.clip_end(r)
        secs = seg_frames((max(0.0, lo), hi), len(fr[r["item"]]), k)
        subs = " ".join(x["text"] for x in cues[r["item"]] if x["end"] > lo and x["start"] < hi)
        return {"frames": [unsquash(fr[r["item"]][j], ar[r["item"]], VL_FRAME_PX) for j in secs],
                "text": f"Subtitles: {subs}" if subs else "Subtitles: (none)"}

    runs["union"] = {q["id"]: union_list(runs, q["id"]) for q in qs}
    item_hit = [0, 0]
    for q in qs:
        ti = top_items(runs["union"][q["id"]])
        item_hit[0] += ti[0] == q["item"]
        item_hit[1] += q["item"] in ti
    print(f"stage 1 (union RRF) picks the target item: top-1 {item_hit[0]}/{len(qs)}, top-2 {item_hit[1]}/{len(qs)}")

    want = set(args.specs.split(",")) if getattr(args, "specs", None) else None
    for name, base, depth, k in RERANK_SPECS:
        if base not in runs or (want and name not in want):
            continue
        runs[name] = {}
        for q in qs:
            if stop := guard(args, t0):
                break
            cands = runs[base][q["id"]]
            top = cands[:depth]
            keys = [f"{q['id']}|{r['item']}|{r['t']:.1f}|{probe.clip_end(r):.1f}|{k}" for r in top]
            todo = [i for i, key in enumerate(keys) if key not in cache]
            if todo:
                if rr is None:
                    rr = load_reranker()
                t1 = time.time()
                for i, s in zip(todo, rerank_scores(rr, q["text"], [doc(top[i], k) for i in todo])):
                    cache[keys[i]] = s
                times.append((time.time() - t1) / len(todo))
                new += len(todo)
                RERANK_CACHE.write_text(json.dumps(cache))
            order = sorted(range(len(top)), key=lambda i: -cache[keys[i]])
            runs[name][q["id"]] = [{**top[i], "score": round(cache[keys[i]], 4)} for i in order] + cands[depth:]
        if stop:
            del runs[name]
            break
        print(f"{name}: {len(qs)} queries", flush=True)
    if "rerank-union" in runs:  # two-stage: keep the reranked moments of the 2 items stage 1 picked
        runs["rerank-union-2item"] = {}
        for q in qs:
            ti = top_items(runs["union"][q["id"]])
            rl = runs["rerank-union"][q["id"]]
            runs["rerank-union-2item"][q["id"]] = [r for r in rl if r["item"] in ti] + [r for r in rl if r["item"] not in ti]
    (probe.out("runs.json")).write_text(json.dumps(runs), encoding="utf-8")
    med = sorted(times)[len(times) // 2] if times else 0
    print(f"{'STOPPED: ' + stop + '. ' if stop else ''}rerank done in {time.time() - t0:.0f}s; {new} new pairs; "
          f"median {med * 1000:.0f} ms per candidate on GPU")
    return 0


# --------------------------------------------------------------------------- local viewer

VIEW_DIR = PRIVATE / "viewer"
THUMB_W, STRIP_N = 192, 5


def cmd_viewer(args) -> int:
    """Write docs/private/probe/viewer.html (+ viewer/ thumbnails) for the user to inspect results.

    Everything is built from local caches; nothing is printed except counts."""
    import html as _html
    runs = json.loads((probe.out("runs.json")).read_text(encoding="utf-8"))
    pool = load_pool_v()
    qs = queries()
    its = {it["id"]: it for it in items()}
    qa_path = PRIVATE / "qanalysis.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8")) if qa_path.exists() else {}
    cues = {k: probe.parse_srt(it["subs_path"]) for k, it in its.items()}
    caps = {k: (json.loads(p.read_text(encoding="utf-8")) if (p := DATA / f"captions-{k}.json").exists() else [])
            for k in its}
    frames = {k: frames1(k) for k in its}
    ars = {k: aspect(it) for k, it in its.items()}
    (VIEW_DIR).mkdir(exist_ok=True)
    made = 0

    def thumb(item: str, sec: int) -> str:
        nonlocal made
        fr = frames[item]
        sec = max(0, min(sec, len(fr) - 1))
        name = f"{item}-{sec:05d}.jpg"
        path = VIEW_DIR / name
        if not path.exists():
            unsquash(fr[sec], ars[item], THUMB_W).save(path, quality=72)
            made += 1
        return f"viewer/{name}"

    def strip(item: str, lo: float, hi: float) -> list[list]:
        a, b = int(max(0, lo)), int(max(lo + 1, hi))
        n = min(STRIP_N, b - a)
        secs = sorted({a + round(i * (b - a - 1) / max(1, n - 1)) for i in range(n)})
        return [[s, thumb(item, s)] for s in secs]

    clips_out = {}  # qid -> list of clip dicts (index = pooled clip)
    for q in qs:
        out = []
        for c in pool.get(q["id"], []):
            lo = c["t"] - probe.JUDGE_LEAD_S
            hi = c.get("end", c["t"] + probe.JUDGE_AFTER_S)
            it = its[c["item"]]
            out.append({
                "item": c["item"], "t": c["t"], "lo": round(lo, 1), "hi": round(hi, 1),
                "ai": c.get("ai"), "why": c.get("ai_why") or "", "user": c.get("verdict"),
                "strip": strip(c["item"], lo, hi),
                "subs": [[round(x["start"], 1), x["text"]] for x in cues[c["item"]] if x["end"] > lo and x["start"] < hi],
                "caps": [[round(x["start"], 1), x["text"]] for x in caps[c["item"]] if x["end"] > lo and x["start"] < hi],
                "mpv": f'mpv --start={max(0, lo):.1f} --end={hi:.1f} "{it["path"]}"',
            })
        clips_out[q["id"]] = out

    results = {}  # variant -> qid -> [[clip index or -1, rank, score, item, t]]
    for v, per_q in runs.items():
        results[v] = {}
        for q in qs:
            rows = []
            for rank, r in enumerate(per_q.get(q["id"], [])[:args.depth], 1):
                c = probe.match(pool.get(q["id"], []), r)
                idx = pool[q["id"]].index(c) if c else -1
                rows.append([idx, rank, round(float(r.get("score", 0)), 4), r["item"], round(r["t"], 1)])
            results[v][q["id"]] = rows

    data = {
        "queries": [{"id": q["id"], "set": q.get("set", "A"), "category": q["category"], "item": q["item"],
                     "text": q["text"], "answer": q.get("answer", ""), "origin": q.get("origin", ""),
                     "analysis": qa.get(q["id"])} for q in qs],
        "items": {k: Path(it["file"]).stem for k, it in its.items()},
        "variants": list(runs),
        "clips": clips_out,
        "results": results,
        "depth": args.depth,
    }
    page = VIEWER_HTML.replace("/*DATA*/", json.dumps(data).replace("</", "<\\/"))
    (probe.out("viewer.html")).write_text(page, encoding="utf-8")
    n_clips = sum(len(v) for v in clips_out.values())
    print(f"viewer.html: {len(qs)} queries, {len(runs)} variants, {n_clips} clips; {made} new thumbnails")
    return 0


VIEWER_HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Probe viewer (private)</title>
<style>
:root{--bg:#111418;--panel:#1a1f25;--line:#2a313a;--text:#e6e9ee;--mute:#8b95a3;--yes:#2fb36b;--no:#d9534f;--skip:#5b6573;--pend:#c9a227;--acc:#5aa9ff}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--text);display:flex;height:100vh}
#side{width:300px;border-right:1px solid var(--line);overflow:auto;flex:none}
#main{flex:1;overflow:auto;padding:18px 22px}
h1{font-size:17px;margin:0 0 4px}h2{font-size:15px;margin:22px 0 8px}
.mute{color:var(--mute)}.small{font-size:12px}
#side .q{padding:7px 12px;border-bottom:1px solid var(--line);cursor:pointer}
#side .q:hover,#side .q.on{background:var(--panel)}
#side .q b{font-weight:600}
.tag{display:inline-block;padding:0 6px;border-radius:9px;background:var(--line);font-size:11px;margin-right:4px}
table{border-collapse:collapse;font-size:13px}td,th{border:1px solid var(--line);padding:3px 7px;text-align:left}
th{background:var(--panel);position:sticky;top:0}
td.n{text-align:right;font-variant-numeric:tabular-nums}
tr.vrow:hover{background:var(--panel);cursor:pointer}
.row{display:flex;gap:8px;overflow-x:auto;padding:4px 0 10px}
.card{flex:none;width:200px;background:var(--panel);border:2px solid var(--line);border-radius:6px;padding:4px;cursor:pointer}
.card.yes{border-color:var(--yes)}.card.no{border-color:var(--no)}.card.pend{border-color:var(--pend)}
.card img{width:192px;display:block;border-radius:3px}
.card .meta{display:flex;justify-content:space-between;font-size:12px;margin-top:3px}
.badge{font-size:11px;padding:0 5px;border-radius:8px;color:#fff}
.b-yes{background:var(--yes)}.b-no{background:var(--no)}.b-skip{background:var(--skip)}.b-pend{background:var(--pend);color:#111}
.vlabel{font-weight:600;margin-top:10px}
#detail{position:fixed;right:0;top:0;bottom:0;width:min(760px,60vw);background:#0d1014;border-left:1px solid var(--line);overflow:auto;padding:16px;display:none}
#detail img{width:calc(20% - 4px);margin-right:4px;border-radius:3px;vertical-align:top}
#detail .close{float:right;cursor:pointer;font-size:20px}
pre{white-space:pre-wrap;background:var(--panel);padding:8px;border-radius:4px;font-size:12px}
button{background:var(--line);color:var(--text);border:0;padding:4px 10px;border-radius:4px;cursor:pointer}
.hit{color:var(--yes);font-weight:600}.miss{color:var(--mute)}.unk{color:var(--pend)}
label{margin-right:12px}
</style></head><body>
<div id="side"></div><div id="main"></div><div id="detail"></div>
<script>
const D = /*DATA*/;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const hms = t => { t = Math.max(0, Math.round(t)); const h = Math.floor(t/3600), m = Math.floor(t%3600/60), s = t%60;
  return (h ? h + ":" + String(m).padStart(2,"0") : m) + ":" + String(s).padStart(2,"0"); };
let judge = "ai";
const verdict = c => c ? (judge === "ai" ? c.ai : judge === "user" ? c.user : (c.user ?? c.ai)) : undefined;
function state(qid, idx, firstHitRank, rank) {
  if (idx < 0) return "skip";
  const v = verdict(D.clips[qid][idx]);
  if (v === true) return "yes"; if (v === false) return "no";
  return (firstHitRank !== null && rank > firstHitRank) ? "skip" : "pend";
}
function firstHit(v, qid) {           // rank of first confirmed hit, "?" if an earlier clip is unjudged, null if none
  for (const [idx, rank] of D.results[v][qid]) {
    const val = idx >= 0 ? verdict(D.clips[qid][idx]) : null;
    if (val === true) return rank; if (val == null) return "?";
  }
  return null;
}
function summary() {
  const sets = {A: D.queries.filter(q => q.set === "A"), B: D.queries.filter(q => q.set === "B")};
  const rows = D.variants.map(v => {
    const r = {v};
    for (const [s, qs] of Object.entries(sets)) {
      const f = qs.map(q => firstHit(v, q.id));
      r[s] = f.filter(x => typeof x === "number").length;
      r[s + "mrr"] = f.reduce((a, x) => a + (typeof x === "number" ? 1 / x : 0), 0) / qs.length;
      r[s + "unk"] = f.filter(x => x === "?").length;
      r[s + "n"] = qs.length;
    }
    return r;
  }).sort((a, b) => b.B - a.B || b.Bmrr - a.Bmrr);
  return rows;
}
function renderSide(active) {
  $("#side").innerHTML = `<div class="q ${active ? "" : "on"}" onclick="showOverview()"><b>Overview</b><div class="small mute">all variants, A vs B</div></div>` +
    D.queries.map(q => {
      const hits = D.variants.filter(v => typeof firstHit(v, q.id) === "number").length;
      return `<div class="q ${active === q.id ? "on" : ""}" onclick="showQuery('${q.id}')">
        <b>${q.id}</b> <span class="tag">${q.set}</span><span class="tag">${esc(q.category)}</span>
        <span class="small ${hits ? "hit" : "miss"}">${hits}/${D.variants.length}</span>
        <div class="small">${esc(q.text)}</div></div>`;
    }).join("");
}
function judgeToggle() {
  return `<div class="small" style="margin:6px 0 10px">Judge:
    <label><input type="radio" name="j" ${judge === "ai" ? "checked" : ""} onchange="setJudge('ai')"> local AI</label>
    <label><input type="radio" name="j" ${judge === "user" ? "checked" : ""} onchange="setJudge('user')"> yours (mpv)</label>
    <label><input type="radio" name="j" ${judge === "combined" ? "checked" : ""} onchange="setJudge('combined')"> yours where given, else AI</label></div>`;
}
let current = null;
function setJudge(j) { judge = j; current ? showQuery(current) : showOverview(); }
function showOverview() {
  current = null; renderSide(null); $("#detail").style.display = "none";
  const rows = summary();
  $("#main").innerHTML = `<h1>Direction probe: all variants</h1>
    <div class="mute small">Hits = queries with a correct clip in the top ${D.depth}. MRR = mean of 1/rank of the first hit.
    "?" = not settled (an earlier clip has no verdict). Sorted by held-out set B. Click a variant to see its misses.</div>
    ${judgeToggle()}
    <table><tr><th>variant</th><th>A hits</th><th>A MRR</th><th>A ?</th><th>B hits</th><th>B MRR</th><th>B ?</th></tr>
    ${rows.map(r => `<tr class="vrow" onclick="showVariant('${r.v}')"><td>${r.v}</td>
      <td class="n">${r.A}/${r.An}</td><td class="n">${r.Amrr.toFixed(2)}</td><td class="n">${r.Aunk || ""}</td>
      <td class="n">${r.B}/${r.Bn}</td><td class="n">${r.Bmrr.toFixed(2)}</td><td class="n">${r.Bunk || ""}</td></tr>`).join("")}
    </table>
    <h2>Per query: first-hit rank by variant</h2>
    <div style="overflow:auto"><table><tr><th>query</th>${D.variants.map(v => `<th class="small">${v}</th>`).join("")}</tr>
    ${D.queries.map(q => `<tr><td><a href="#" onclick="showQuery('${q.id}');return false" style="color:var(--acc)">${q.id}</a> <span class="tag">${q.set}</span></td>
      ${D.variants.map(v => { const f = firstHit(v, q.id);
        return `<td class="n ${typeof f === "number" ? "hit" : f === "?" ? "unk" : "miss"}">${f ?? "–"}</td>`; }).join("")}</tr>`).join("")}
    </table></div>`;
}
function showVariant(v) {
  const miss = D.queries.filter(q => firstHit(v, q.id) === null);
  $("#main").innerHTML = `<h1>${v}</h1><div class="mute small"><a href="#" onclick="showOverview();return false" style="color:var(--acc)">← overview</a></div>
    <h2>No hit in top ${D.depth} (${miss.length})</h2>` +
    miss.map(q => `<div class="vlabel"><a href="#" onclick="showQuery('${q.id}');return false" style="color:var(--acc)">${q.id}</a> ${esc(q.text)}</div>` + cards(v, q.id)).join("");
}
function cards(v, qid) {
  const f = firstHit(v, qid), fr = typeof f === "number" ? f : null;
  return `<div class="row">` + D.results[v][qid].map(([idx, rank, score, item, t]) => {
    const c = idx >= 0 ? D.clips[qid][idx] : null, st = state(qid, idx, fr, rank);
    const label = {yes: "yes", no: "no", skip: "not judged", pend: "pending"}[st];
    return `<div class="card ${st}" onclick="showClip('${qid}',${idx},'${v}',${rank})">
      ${c ? `<img loading="lazy" src="${c.strip[0][1]}">` : `<div class="small mute">not pooled</div>`}
      <div class="meta"><span>#${rank} · ${esc(item)} ${hms(t)}</span><span class="badge b-${st}">${label}</span></div>
      <div class="small mute">score ${score}</div></div>`;
  }).join("") + `</div>`;
}
function showQuery(qid) {
  current = qid; renderSide(qid); $("#detail").style.display = "none";
  const q = D.queries.find(x => x.id === qid), a = q.analysis;
  const order = [...D.variants].sort((x, y) => {
    const fx = firstHit(x, qid), fy = firstHit(y, qid), k = f => typeof f === "number" ? f : f === "?" ? 50 : 99;
    return k(fx) - k(fy);
  });
  $("#main").innerHTML = `<h1>${q.id} · ${esc(q.text)}</h1>
    <div class="small"><span class="tag">set ${q.set}</span><span class="tag">${esc(q.category)}</span>
      target item: <b>${esc(q.item)}</b> (${esc(D.items[q.item] || "")})</div>
    <div class="small mute">Expected: ${esc(q.answer)} ${q.origin ? "· origin: " + esc(q.origin) : ""}</div>
    ${a ? `<div class="small mute">LLM analysis: type <b>${esc(a.type)}</b> · caption rewrite “${esc(a.caption)}” · parts: ${a.parts.map(esc).join(" | ")}</div>` : ""}
    ${judgeToggle()}
    <div class="small mute">Variants ordered by first-hit rank. Border: green = judged correct, red = wrong, yellow = not judged yet, grey = not needed (below an earlier hit).</div>` +
    order.map(v => { const f = firstHit(v, qid);
      return `<div class="vlabel">${v} <span class="small ${typeof f === "number" ? "hit" : f === "?" ? "unk" : "miss"}">first hit: ${f ?? "none"}</span></div>` + cards(v, qid); }).join("");
}
function showClip(qid, idx, v, rank) {
  if (idx < 0) return;
  const c = D.clips[qid][idx];
  const also = D.variants.flatMap(w => D.results[w][qid].filter(r => r[0] === idx).map(r => `${w} #${r[1]}`));
  const el = $("#detail"); el.style.display = "block";
  el.innerHTML = `<span class="close" onclick="this.parentNode.style.display='none'">×</span>
    <h1>${esc(c.item)} ${hms(c.lo)}–${hms(c.hi)}</h1>
    <div class="small mute">opened from ${v} #${rank} · query ${qid}</div>
    <div style="margin:10px 0">${c.strip.map(([s, src]) => `<img src="${src}" title="${hms(s)}">`).join("")}</div>
    <div class="small mute">${c.strip.map(([s]) => hms(s)).join(" · ")}</div>
    <h2>Verdicts</h2>
    <div>Local AI: <b class="${c.ai === true ? "hit" : c.ai === false ? "miss" : "unk"}">${c.ai === true ? "yes" : c.ai === false ? "no" : "none"}</b>
      ${c.why ? `<div class="small">“${esc(c.why)}”</div>` : ""}</div>
    <div>Yours: <b>${c.user === true ? "yes" : c.user === false ? "no" : "none"}</b></div>
    <h2>Play it</h2><pre id="mpvcmd">${esc(c.mpv)}</pre>
    <button onclick="navigator.clipboard.writeText(document.getElementById('mpvcmd').textContent)">Copy mpv command</button>
    <h2>Returned by (${also.length})</h2><div class="small">${also.map(esc).join(" · ")}</div>
    <h2>Subtitles in this span</h2>${c.subs.length ? `<pre>${c.subs.map(([s, t]) => hms(s) + "  " + esc(t)).join("\n")}</pre>` : `<div class="small mute">none</div>`}
    <h2>Captions (local VLM) overlapping</h2>${c.caps.length ? `<pre>${c.caps.map(([s, t]) => hms(s) + "  " + esc(t)).join("\n")}</pre>` : `<div class="small mute">none</div>`}`;
}
showOverview();
</script></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("decode")
    sub.add_parser("shots")
    e = sub.add_parser("embed")
    e.add_argument("--model", choices=["b16", "so400m", "pe"], default="b16")
    e.add_argument("--batch", type=int, default=64)
    for name in ("caption", "vlembed"):
        c = sub.add_parser(name)
        c.add_argument("--batch", type=int, default=8)
        c.add_argument("--frames", type=int, default=3, help="frames per segment (caption only; vlembed uses VL_FRAMES)")
        c.add_argument("--max-temp", type=int, default=85)
        c.add_argument("--max-mem", type=int, default=7400)
        c.add_argument("--max-minutes", type=float, default=240)
    sub.add_parser("analyze")
    sub.add_parser("audio")
    sub.add_parser("soundq")
    s = sub.add_parser("search2")
    s.add_argument("--keep", type=int, default=100, help="results kept per variant (pool uses top 10)")
    s.add_argument("--frames-best", default="f1-b16", help="frame producer used inside fusions")
    r = sub.add_parser("report2")
    r.add_argument("--judge", choices=["ai", "verdict", "claude", "trusted", "combined"], default="ai")
    r.add_argument("--depth", type=int, default=10)
    rv = sub.add_parser("review")
    rv.add_argument("--length", type=float, default=10.0)
    rv.add_argument("--summary", action="store_true", help="print AI-vs-you agreement counts only")
    kp = sub.add_parser("kpeval")
    kp.add_argument("--category", help="comma list, e.g. action,composite")
    kp.add_argument("--only", help="comma list of variant prefixes")
    kp.add_argument("--write", action="store_true", help="append the table to kpeval.md")
    sh = sub.add_parser("sheets")
    sh.add_argument("--source", choices=["review", "first", "calib"], default="review")
    sh.add_argument("--only", help="variant prefixes (source=first)")
    sh.add_argument("--depth", type=int, default=10)
    sh.add_argument("--limit", type=int, default=12)
    cvp = sub.add_parser("cverdict")
    cvp.add_argument("--set", required=True)
    rk = sub.add_parser("rerank")
    rk.add_argument("--specs", help="comma list of RERANK_SPECS names to run (default: all)")
    rk.add_argument("--max-temp", type=int, default=85)
    rk.add_argument("--max-mem", type=int, default=7400)
    rk.add_argument("--max-minutes", type=float, default=120)
    w = sub.add_parser("viewer")
    w.add_argument("--depth", type=int, default=10)
    args = ap.parse_args()
    return {"viewer": cmd_viewer, "review": cmd_review, "kpeval": cmd_kpeval, "sheets": cmd_sheets, "cverdict": cmd_cverdict, "audio": cmd_audio, "soundq": cmd_soundq, "rerank": cmd_rerank, "decode": cmd_decode, "shots": cmd_shots, "embed": cmd_embed, "caption": cmd_caption,
            "vlembed": cmd_vlembed, "analyze": cmd_analyze, "search2": cmd_search2,
            "report2": cmd_report2}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
