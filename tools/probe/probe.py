"""Direction probe (throwaway prototype, not production code).

Indexes a few probe items (listed in docs/private/probe/items.yaml, never in this repo) with
several retrieval variants, pools their top results blind, lets a human judge each clip in mpv,
and reports per variant. Directional only; decisions stay with the ADR-004 eval.

  python probe.py frames --model b16      # decode a frame every 2 s, embed (GPU)
  python probe.py frames --model so400m
  python probe.py subs                    # subtitle windows: BM25 + dense embeddings
  python probe.py search                  # every query through every variant -> runs.json
  python probe.py pool                    # dedupe + shuffle top 10s -> pool.yaml (variants hidden)
  python probe.py judge [--depth 5]       # run in your own terminal: mpv + y/n, resumable;
                                          #   skips clips that cannot change any variant's first hit
  python probe.py aijudge                 # local VLM judges every pooled clip (proxy for the user)
  python probe.py latency                 # CPU query-time cost per variant -> latency.md
  python probe.py report [--depth N]      # -> docs/private/probe/report.md (user, AI, agreement)

Media, frames and subtitle text stay on this machine; nothing here is uploaded. The AI judge
runs locally and its reasons stay in the private pool file.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from evaltool import find_mpv  # noqa: E402


def main_repo() -> Path:
    out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True, check=True, cwd=Path(__file__).parent)
    return Path(out.stdout.strip()).parent


REPO = main_repo()
PRIVATE = REPO / "docs" / "private" / "probe"
DATA = REPO / "data" / "probe"
SET = os.environ.get("PROBE_SET", "")  # e.g. "distract": adds items-<SET>.yaml, writes <name>-<SET>.<ext>
SFX = f"-{SET}" if SET else ""


def out(name: str) -> Path:
    """Output file for the current item set (the base set keeps the plain names)."""
    stem, dot, ext = name.rpartition(".")
    return PRIVATE / (f"{stem}{SFX}.{ext}" if dot else name + SFX)
FRAME_EVERY_S = 2.0
RAW_SIZE = 384  # frames cached square-resized (SigLIP squashes, it does not crop)
TOP_K = 10
NMS_S = 10.0  # results closer than this in one item count as one result
POOL_MERGE_S = 6.0  # clips this close across variants are judged once

IMAGE_MODELS = {
    "b16": "google/siglip2-base-patch16-256",
    "so400m": "google/siglip2-so400m-patch14-384",
}
TEXT_MODEL = "BAAI/bge-base-en-v1.5"
TEXT_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
VARIANTS = ["frames-b16", "frames-so400m", "subs-bm25", "subs-dense", "fused-rrf"]


def load_yaml(p: Path):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def items() -> list[dict]:
    res = []
    for f in ["items.yaml"] + ([f"items-{SET}.yaml"] if SET else []):
        cfg = load_yaml(PRIVATE / f)
        root = Path(cfg["root"])
        res += [{**it, "path": root / it["file"], "subs_path": root / it["subs"]} for it in cfg["items"]]
    return res


def queries() -> list[dict]:
    return load_yaml(PRIVATE / "queries.yaml")["queries"]


def device():
    import torch
    return "cuda" if torch.cuda.is_available() else "cpu"


# --------------------------------------------------------------------------- frames

def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def decode_frames(it: dict) -> Path:
    """Cache frames every 2 s as a uint8 memmap (N, 384, 384, 3). Stays in data/ (gitignored)."""
    out = DATA / f"raw-{it['id']}.u8"
    meta = DATA / f"raw-{it['id']}.json"
    if meta.exists():
        return out
    DATA.mkdir(parents=True, exist_ok=True)
    frame_bytes = RAW_SIZE * RAW_SIZE * 3
    est = int(duration(it["path"]) / FRAME_EVERY_S) + 2
    vf = f"fps=1/{FRAME_EVERY_S},scale={RAW_SIZE}:{RAW_SIZE}:flags=bicubic"
    for hw in (["-hwaccel", "cuda"], []):
        cmd = ["ffmpeg", "-v", "error", *hw, "-i", str(it["path"]), "-an", "-sn", "-vf", vf,
               "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        n = 0
        with open(out, "wb") as f:
            while chunk := proc.stdout.read(frame_bytes):
                if len(chunk) < frame_bytes:
                    break
                f.write(chunk)
                n += 1
                if n % 250 == 0:
                    print(f"  {it['id']}: {n}/{est} frames", flush=True)
        if proc.wait() == 0 and n > 0:
            meta.write_text(json.dumps({"n": n, "every_s": FRAME_EVERY_S}))
            print(f"  {it['id']}: {n} frames decoded")
            return out
        print(f"  {it['id']}: decode failed with {hw or 'software'}; retrying", flush=True)
    sys.exit(f"could not decode {it['id']}")


def load_image_model(name: str):
    import torch
    from transformers import AutoModel, AutoProcessor
    model = AutoModel.from_pretrained(IMAGE_MODELS[name], torch_dtype=torch.float16).to(device()).eval()
    return model, AutoProcessor.from_pretrained(IMAGE_MODELS[name])


def as_tensor(x):
    """transformers 5 may return a ModelOutput where 4.x returned a tensor."""
    return x if hasattr(x, "norm") else x.pooler_output


def cmd_frames(args) -> int:
    import torch
    model, proc = load_image_model(args.model)
    for it in items():
        emb_path = DATA / f"frames-{args.model}-{it['id']}.npy"
        if emb_path.exists():
            print(f"{it['id']}: already embedded with {args.model}")
            continue
        raw = decode_frames(it)
        n = json.loads((DATA / f"raw-{it['id']}.json").read_text())["n"]
        frames = np.memmap(raw, dtype=np.uint8, mode="r", shape=(n, RAW_SIZE, RAW_SIZE, 3))
        embs = []
        for i in range(0, n, args.batch):
            batch = [frames[j] for j in range(i, min(i + args.batch, n))]
            inputs = proc(images=batch, return_tensors="pt").to(device())
            with torch.no_grad():
                e = as_tensor(model.get_image_features(pixel_values=inputs["pixel_values"].half()))
            embs.append(torch.nn.functional.normalize(e.float(), dim=-1).cpu().numpy())
        np.save(emb_path, np.concatenate(embs).astype(np.float16))
        print(f"{it['id']}: embedded {n} frames with {args.model}")
    return 0


def embed_image_queries(name: str, texts: list[str]) -> np.ndarray:
    import torch
    model, proc = load_image_model(name)
    inputs = proc(text=[t.lower() for t in texts], padding="max_length", max_length=64,
                  truncation=True, return_tensors="pt").to(device())
    with torch.no_grad():
        e = as_tensor(model.get_text_features(**inputs))
    out = torch.nn.functional.normalize(e.float(), dim=-1).cpu().numpy()
    del model
    torch.cuda.empty_cache()
    return out


# --------------------------------------------------------------------------- subtitles

TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")
TAG = re.compile(r"<[^>]+>|\{[^}]+\}")
STOP = set("a an the and or of to in on at is are was were be it its this that with for as by "
           "from his her their he she they i you we me my your our".split())


def parse_srt(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = block.strip().split("\n")
        for k, line in enumerate(lines):
            m = TIME.search(line)
            if m:
                g = [int(x) for x in m.groups()]
                start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
                end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
                body = TAG.sub("", " ".join(lines[k + 1:])).strip()
                if body:
                    cues.append({"start": start, "end": end, "text": body})
                break
    return cues


def windows(cues: list[dict], size: int = 3) -> list[dict]:
    """Sliding windows of `size` consecutive cues, stride 1; timestamp = first cue's start, plus end."""
    return [{"start": cues[i]["start"], "end": cues[min(i + size, len(cues)) - 1]["end"],
             "text": " ".join(c["text"] for c in cues[i:i + size])}
            for i in range(max(1, len(cues) - size + 1))]


def tokens(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", s.lower()) if w not in STOP]


def cmd_subs(_args) -> int:
    from sentence_transformers import SentenceTransformer
    DATA.mkdir(parents=True, exist_ok=True)
    model = SentenceTransformer(TEXT_MODEL, device=device())
    for it in items():
        wins = windows(parse_srt(it["subs_path"]))
        emb = model.encode([w["text"] for w in wins], normalize_embeddings=True, batch_size=64)
        (DATA / f"subs-{it['id']}.json").write_text(json.dumps(wins), encoding="utf-8")
        np.save(DATA / f"subs-dense-{it['id']}.npy", emb.astype(np.float16))
        print(f"{it['id']}: {len(wins)} subtitle windows")
    return 0


# --------------------------------------------------------------------------- search

def nms(cands: list[tuple], k: int = TOP_K) -> list[dict]:
    """cands: (score, item, t[, end]). Keep the best, drop others within NMS_S in the same item.
    `end` (subtitle windows) is where the matched text stops: a hit may be said well after t."""
    picked: list[dict] = []
    for score, item, t, *end in sorted(cands, key=lambda c: -c[0]):
        if any(p["item"] == item and abs(p["t"] - t) < NMS_S for p in picked):
            continue
        picked.append({"item": item, "t": round(t, 2), "score": float(score)})
        if end and end[0] is not None:
            picked[-1]["end"] = round(end[0], 2)
        if len(picked) == k:
            break
    return picked


def frame_candidates(name: str, qvecs: np.ndarray, n: int = 400) -> list[list[tuple]]:
    per_q = [[] for _ in range(len(qvecs))]
    for it in items():
        e = np.load(DATA / f"frames-{name}-{it['id']}.npy").astype(np.float32)
        sims = qvecs @ e.T
        for qi in range(len(qvecs)):
            top = np.argsort(-sims[qi])[:n]
            per_q[qi] += [(sims[qi, j], it["id"], j * FRAME_EVERY_S) for j in top]
    return per_q


def subs_candidates(qs: list[dict]) -> tuple[list[list[tuple]], list[list[tuple]]]:
    from rank_bm25 import BM25Okapi
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(TEXT_MODEL, device=device())
    qv = model.encode([TEXT_QUERY_PREFIX + q["text"] for q in qs], normalize_embeddings=True)
    wins, dense = [], []
    for it in items():
        for w, e in zip(json.loads((DATA / f"subs-{it['id']}.json").read_text(encoding="utf-8")),
                        np.load(DATA / f"subs-dense-{it['id']}.npy").astype(np.float32)):
            wins.append((it["id"], w["start"], w["text"], w["end"]))
            dense.append(e)
    bm25 = BM25Okapi([tokens(w[2]) or ["_"] for w in wins])  # one index over all items
    dense = np.stack(dense)
    bm, de = [], []
    for qi, q in enumerate(qs):
        s = bm25.get_scores(tokens(q["text"]))
        bm.append([(s[j], wins[j][0], wins[j][1], wins[j][3]) for j in np.argsort(-s)[:400] if s[j] > 0])
        d = dense @ qv[qi]
        de.append([(d[j], wins[j][0], wins[j][1], wins[j][3]) for j in np.argsort(-d)[:400]])
    return bm, de


def rrf(lists: list[list[dict]], k: int = 60) -> list[dict]:
    """Fuse NMS'd lists (each deep, not just top 10) on 10 s buckets; keep best constituent time."""
    score: dict = defaultdict(float)
    when: dict = {}
    for lst in lists:
        for rank, r in enumerate(lst):
            key = (r["item"], int(r["t"] // NMS_S))
            score[key] += 1 / (k + rank + 1)
            if key not in when or rank < when[key][0]:
                when[key] = (rank, r["t"], r.get("end"))
    return nms([(s, key[0], when[key][1], when[key][2]) for key, s in score.items()])


def cmd_search(_args) -> int:
    qs = queries()
    texts = [q["text"] for q in qs]
    runs: dict = {v: {} for v in VARIANTS}
    deep_b16 = []
    for name in IMAGE_MODELS:
        if not all((DATA / f"frames-{name}-{it['id']}.npy").exists() for it in items()):
            print(f"skip frames-{name}: not embedded")
            runs.pop(f"frames-{name}")
            continue
        cands = frame_candidates(name, embed_image_queries(name, texts))
        for q, c in zip(qs, cands):
            runs[f"frames-{name}"][q["id"]] = nms(c)
        if name == "b16":
            deep_b16 = [nms(c, k=200) for c in cands]
    bm, de = subs_candidates(qs)
    for qi, q in enumerate(qs):
        runs["subs-bm25"][q["id"]] = nms(bm[qi])
        runs["subs-dense"][q["id"]] = nms(de[qi])
        runs["fused-rrf"][q["id"]] = rrf([deep_b16[qi], nms(bm[qi], k=200), nms(de[qi], k=200)])
    (out("runs.json")).write_text(json.dumps(runs, indent=1), encoding="utf-8")
    print(f"runs.json: {len(runs)} variants x {len(qs)} queries")
    return 0


# --------------------------------------------------------------------------- pool / judge

VERDICT_FIELDS = ("verdict", "ai", "ai_why")


def cmd_pool(args) -> int:
    runs = json.loads((out("runs.json")).read_text(encoding="utf-8"))
    old = {}
    if (out("pool.yaml")).exists():  # keep earlier verdicts if re-pooling
        for qid, clips in (load_yaml(out("pool.yaml")) or {}).items():
            for c in clips:
                old[(qid, c["item"], c["t"])] = {k: c[k] for k in (*VERDICT_FIELDS, "end") if k in c}
    rng = random.Random(args.seed)
    pool = {}
    for q in queries():
        clips: list[dict] = []
        for v in runs.values():
            for r in v.get(q["id"], [])[:args.depth]:
                c = match(clips, r)
                if c is None:
                    clips.append({"item": r["item"], "t": r["t"], "end": clip_end(r)})
                else:  # the judged clip must cover everything merged into it
                    c["end"] = max(c["end"], clip_end(r))
        rng.shuffle(clips)
        for c in clips:
            prev = old.get((q["id"], c["item"], c["t"]), {})
            c.update({k: prev.get(k) for k in VERDICT_FIELDS})
            if prev and prev.get("end", c["t"] + JUDGE_AFTER_S) < c["end"]:  # span grew: judge again
                c.update(dict.fromkeys(VERDICT_FIELDS))
        pool[q["id"]] = clips
    (out("pool.yaml")).write_text(yaml.safe_dump(pool, sort_keys=False), encoding="utf-8")
    print(f"pool.yaml: {sum(len(c) for c in pool.values())} clips over {len(pool)} queries")
    return 0


JUDGE_LEAD_S, JUDGE_AFTER_S, JUDGE_MAX_S = 2.0, 6.0, 20.0


def clip_end(r: dict) -> float:
    """A judged clip runs from t - 2 s to here: 6 s past t, or 1 s past a subtitle window's end."""
    return round(min(max(r["t"] + JUDGE_AFTER_S, r.get("end", 0) + 1.0), r["t"] + JUDGE_MAX_S), 2)


def match(clips: list[dict], r: dict) -> dict | None:
    """The pooled clip a run result was merged into (same rule as pooling)."""
    return next((c for c in clips if c["item"] == r["item"] and abs(c["t"] - r["t"]) < POOL_MERGE_S), None)


def clip_ranks(runs: dict, qid: str, clips: list[dict], depth: int) -> list[dict[str, int]]:
    """For each pooled clip: {variant: rank} over the variants that returned it within depth."""
    ranks = [{} for _ in clips]
    for v, rs in runs.items():
        for rank, r in enumerate(rs.get(qid, [])[:depth], 1):
            c = match(clips, r)
            if c is not None:
                ranks[clips.index(c)].setdefault(v, rank)
    return ranks


def still_needed(runs: dict, qid: str, clips: list[dict], ranks: list[dict], i: int, field: str) -> bool:
    """A clip matters only if some variant returning it has no confirmed hit ranked above it.
    Hits@k and first-hit rank never look past a variant's first hit, so the rest can be skipped."""
    for v, rank in ranks[i].items():
        above = [clips[j] for j in range(len(clips)) if 0 < ranks[j].get(v, 10**9) < rank]
        if not any(c.get(field) is True for c in above):
            return True
    return False


def ordered(runs: dict, pool: dict, depth: int) -> list[tuple[str, int, list, list]]:
    """Per query, clips by best rank across variants (ties keep the shuffled order). Variant hidden."""
    out = []
    for qid, clips in pool.items():
        ranks = clip_ranks(runs, qid, clips, depth)
        idx = sorted((i for i in range(len(clips)) if ranks[i]), key=lambda i: min(ranks[i].values()))
        out += [(qid, i, clips, ranks) for i in idx]
    return out


def save_pool(pool: dict) -> None:
    (out("pool.yaml")).write_text(yaml.safe_dump(pool, sort_keys=False), encoding="utf-8")


def cmd_judge(args) -> int:
    pool = load_yaml(out("pool.yaml"))
    runs = json.loads((out("runs.json")).read_text(encoding="utf-8"))
    qs = {q["id"]: q for q in queries()}
    paths = {it["id"]: it["path"] for it in items()}
    mpv = find_mpv()
    todo = [x for x in ordered(runs, pool, args.depth) if x[2][x[1]]["verdict"] is None]
    print(f"up to {len(todo)} clips (top {args.depth}); clips that can no longer change a variant's "
          f"first hit are skipped as you go.\nEach plays ~{args.length}s and closes (q in mpv closes early). "
          "y = it shows/says what the query asks, n = not, r = replay, l = replay 30 s, "
          "s = skip for now, q = save and quit.\n")
    prev_q, shown, skipped = None, 0, 0
    for qid, i, clips, ranks in todo:
        c = clips[i]
        if not still_needed(runs, qid, clips, ranks, i, "verdict"):
            skipped += 1
            continue
        if qid != prev_q:
            print(f"\n=== {qid}: {qs[qid]['text']}")
            prev_q = qid
        shown += 1
        length = args.length
        while True:
            start = max(0.0, c["t"] - args.lead)
            end = max(start + length, c.get("end", 0))
            subprocess.call([mpv, f"--start={start}", f"--end={end}", "--force-window",
                             "--really-quiet", f"--title={qid}: {qs[qid]['text']}",
                             f"--osd-playing-msg={qs[qid]['text']}", "--osd-duration=4000",
                             str(paths[c["item"]])])
            ans = input(f"[{shown}, {skipped} skipped] y/n/r/l/s/q? ").strip().lower()[:1]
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
            save_pool(pool)
    print(f"saved. judged {shown}, skipped {skipped} as unneeded.")
    return 0


# --------------------------------------------------------------------------- AI judge (local VLM)

VLMS = {"4b": "Qwen/Qwen3-VL-4B-Instruct", "8b": "Qwen/Qwen3-VL-8B-Instruct"}
AI_PROMPT = """You are judging one result of a video search over films and TV episodes.

Search query: "{query}"

Above are {n} frames, in order, sampled every 2 seconds across the clip at the result.
Subtitles (dialogue and sound cues) during the clip:
{subs}

Does this clip show, or contain the spoken line, that the query asks for? Paraphrased dialogue
counts if the meaning is the same. The main thing the query describes must actually be present;
a merely similar mood, place or character is not enough.

Reply with JSON only: {{"verdict": "yes" or "no", "reason": "at most 15 words"}}"""


def clip_frames(path: Path, t: float, width: int = 448, lead: float = 2.0, length: float = 8.0) -> list:
    """Frames every 2 s across [t - lead, t - lead + length), 16:9 box, aspect kept. In memory only."""
    from PIL import Image
    start = max(0.0, t - lead)
    w, h = width, width * 9 // 16 // 2 * 2
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-i", str(path), "-t", f"{length:.2f}",
           "-an", "-sn", "-vf", f"fps=1/{FRAME_EVERY_S},scale={w}:{h}:force_original_aspect_ratio=decrease,"
           f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (w * h * 3)
    return [Image.frombytes("RGB", (w, h), raw[k * w * h * 3:(k + 1) * w * h * 3]) for k in range(n)]


def gpu_state() -> tuple[int, int]:
    """(temperature C, memory used MiB) from nvidia-smi."""
    out = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu,memory.used",
                          "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout
    temp, mem = (int(float(x)) for x in out.strip().splitlines()[0].split(","))
    return temp, mem


def cmd_aijudge(args) -> int:
    import os
    from concurrent.futures import ThreadPoolExecutor
    os.environ.setdefault("USE_HUB_KERNELS", "NO")  # hub kernels need Triton, absent on Windows
    import torch
    from transformers import AutoProcessor, BitsAndBytesConfig, Qwen3VLForConditionalGeneration
    pool = load_yaml(out("pool.yaml"))
    if args.reset:
        for c in (c for cl in pool.values() for c in cl):
            c["ai"] = c["ai_why"] = None
        save_pool(pool)
    runs = json.loads((out("runs.json")).read_text(encoding="utf-8"))
    qs = {q["id"]: q for q in queries()}
    its = {it["id"]: it for it in items()}
    cues = {k: parse_srt(it["subs_path"]) for k, it in its.items()}
    vlm = VLMS[args.vlm]
    model = Qwen3VLForConditionalGeneration.from_pretrained(
        vlm, device_map="cuda", use_kernels=False, quantization_config=BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)).eval()
    proc = AutoProcessor.from_pretrained(vlm)
    todo = [x for x in ordered(runs, pool, args.depth) if x[2][x[1]]["ai"] is None]

    def fetch(k):
        c = todo[k][2][todo[k][1]]
        return clip_frames(its[c["item"]]["path"], c["t"], args.width,
                           length=c.get("end", c["t"] + JUDGE_AFTER_S) - c["t"] + JUDGE_LEAD_S)

    ex = ThreadPoolExecutor(1)  # read the next clip from the NAS while the model judges this one
    ahead: dict = {}
    done = skipped = failed = 0
    t0 = time.time()
    stop_reason = ""
    temp = mem = 0
    for k, (qid, i, clips, ranks) in enumerate(todo):
        c = clips[i]
        if args.cut and not still_needed(runs, qid, clips, ranks, i, "ai"):
            skipped += 1
            ahead.pop(k, None)
            continue
        temp, mem = gpu_state()
        if temp >= args.max_temp or mem >= args.max_mem:
            stop_reason = f"GPU {temp} C / {mem} MiB over the limit ({args.max_temp} C / {args.max_mem} MiB)"
            break
        if time.time() - t0 > args.max_minutes * 60:
            stop_reason = f"time limit {args.max_minutes} min"
            break
        frames = (ahead.pop(k) if k in ahead else ex.submit(fetch, k)).result()
        if k + 1 < len(todo):
            ahead[k + 1] = ex.submit(fetch, k + 1)
        lo, hi = c["t"] - JUDGE_LEAD_S, c.get("end", c["t"] + JUDGE_AFTER_S)
        subs = "\n".join(f"- {x['text']}" for x in cues[c["item"]] if x["end"] > lo and x["start"] < hi)
        content = [{"type": "image", "image": f} for f in frames]
        content.append({"type": "text", "text": AI_PROMPT.format(
            query=qs[qid]["text"], n=len(frames), subs=subs or "(none)")})
        inputs = proc.apply_chat_template([{"role": "user", "content": content}], tokenize=True,
                                          add_generation_prompt=True, return_dict=True,
                                          return_tensors="pt").to(model.device)
        with torch.no_grad():
            out = model.generate(**inputs, max_new_tokens=60, do_sample=False)
        reply = proc.batch_decode(out[:, inputs["input_ids"].shape[1]:], skip_special_tokens=True)[0]
        del inputs, out
        torch.cuda.empty_cache()  # clip lengths vary, so cached blocks pile up and trip the memory guard
        m = re.search(r'"verdict"\s*:\s*"(yes|no)"', reply, re.I)
        if not m:
            failed += 1
            continue
        why = re.search(r'"reason"\s*:\s*"([^"]*)"', reply)
        c["ai"] = m.group(1).lower() == "yes"
        c["ai_why"] = why.group(1) if why else ""
        done += 1
        if done % 10 == 0:
            save_pool(pool)
            print(f"  {done} judged, {skipped} skipped, {failed} unparsed; "
                  f"{(time.time() - t0) / done:.1f}s/clip; GPU {temp} C {mem} MiB", flush=True)
    ex.shutdown(cancel_futures=True)
    save_pool(pool)
    left = sum(c["ai"] is None for cl in pool.values() for c in cl)
    # Counts only: reasons describe the media and stay in the private pool file.
    print(f"{'STOPPED: ' + stop_reason + '. ' if stop_reason else ''}AI ({args.vlm}) judged {done}, "
          f"skipped {skipped} as unneeded, {failed} unparsed, {time.time() - t0:.0f}s; "
          f"{left} pooled clips have no AI verdict. Rerun to resume.")
    return 0


# --------------------------------------------------------------------------- latency (CPU)

def cmd_latency(args) -> int:
    """Query-time cost on CPU (ADR-002 serves queries from a CPU service). Indexing is not timed."""
    import platform
    import statistics as st
    import torch
    from rank_bm25 import BM25Okapi
    from sentence_transformers import SentenceTransformer
    torch.set_num_threads(args.threads) if args.threads else None
    qs = [q["text"] for q in queries()]

    def timed(fn, reps=1):
        out = []
        for q in qs:
            fn(q)  # warm caches for this shape
            t = time.perf_counter()
            for _ in range(reps):
                fn(q)
            out.append((time.perf_counter() - t) / reps * 1000)
        return out

    def stats(ms):
        ms = sorted(ms)
        return f"{st.median(ms):.1f} | {ms[int(0.95 * (len(ms) - 1))]:.1f}"

    def top(scores, k=400):
        idx = np.argpartition(-scores, min(k, len(scores) - 1))[:k]
        return idx[np.argsort(-scores[idx])]

    rows = []
    for name, hf in IMAGE_MODELS.items():
        from transformers import AutoModel, AutoProcessor
        t = time.perf_counter()
        model = AutoModel.from_pretrained(hf, dtype=torch.float32).eval()
        proc = AutoProcessor.from_pretrained(hf)
        load_s = time.perf_counter() - t
        emb = np.concatenate([np.load(DATA / f"frames-{name}-{it['id']}.npy") for it in items()]).astype(np.float32)

        def enc(q):
            x = proc(text=[q.lower()], padding="max_length", max_length=64, truncation=True, return_tensors="pt")
            with torch.no_grad():
                return as_tensor(model.get_text_features(**x))[0].numpy()

        qv = enc(qs[0])
        qv = qv / np.linalg.norm(qv)
        rows.append((f"frames-{name}: text encode", stats(timed(enc)), f"load {load_s:.1f}s"))
        rows.append((f"frames-{name}: scan {len(emb)} x {emb.shape[1]} + top-k", stats(timed(lambda q: top(emb @ qv), 20)),
                     f"{emb.nbytes / 2**20:.0f} MiB fp32"))
        del model
    t = time.perf_counter()
    text = SentenceTransformer(TEXT_MODEL, device="cpu")
    load_s = time.perf_counter() - t
    wins = [w for it in items() for w in json.loads((DATA / f"subs-{it['id']}.json").read_text(encoding="utf-8"))]
    dense = np.concatenate([np.load(DATA / f"subs-dense-{it['id']}.npy") for it in items()]).astype(np.float32)
    bm25 = BM25Okapi([tokens(w["text"]) or ["_"] for w in wins])
    rows.append(("subs-dense: text encode", stats(timed(lambda q: text.encode(TEXT_QUERY_PREFIX + q))),
                 f"load {load_s:.1f}s"))
    dv = text.encode(TEXT_QUERY_PREFIX + qs[0], normalize_embeddings=True)
    rows.append((f"subs-dense: scan {len(dense)} + top-k", stats(timed(lambda q: top(dense @ dv), 20)), ""))
    rows.append((f"subs-bm25: score {len(wins)} windows (rank_bm25, pure Python)",
                 stats(timed(lambda q: top(bm25.get_scores(tokens(q))), 5)), ""))
    fake = [[{"item": "x", "t": float(k * 11)} for k in range(200)] for _ in range(3)]
    rows.append(("fused-rrf: fuse 3 x 200 + NMS", stats(timed(lambda q: rrf(fake), 5)), ""))
    cpu = platform.processor() or platform.machine()
    lines = ["# Direction probe: CPU query latency (private)", "",
             f"CPU: {cpu}; torch threads: {torch.get_num_threads()}; {len(qs)} probe queries, "
             "one query at a time, warm. Laptop CPU, not the homelab server.", "",
             "| step | median ms | p95 ms | note |", "|---|---|---|---|"]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    lines += ["", "A query costs one text encode per model used plus the scans; fused = B/16 encode + "
              "bge encode + three scans + fusion. Scans grow linearly with library size; encodes do not."]
    (out("latency.md")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


# --------------------------------------------------------------------------- report

def cmd_report(args) -> int:
    runs = json.loads((out("runs.json")).read_text(encoding="utf-8"))
    runs = {v: {q: r[:args.depth] for q, r in rs.items()} for v, rs in runs.items()}
    pool = load_yaml(out("pool.yaml"))
    qs = queries()

    def first_hit(v, qid, field):
        """Rank of the first hit; None = no hit; '?' = an unjudged clip comes before any hit."""
        for rank, r in enumerate(runs[v].get(qid, []), 1):
            c = match(pool.get(qid, []), r)
            val = c.get(field) if c else None
            if val is True:
                return rank
            if val is None:
                return "?"
        return None

    def section(field: str, who: str) -> list[str]:
        out = [f"## Judged by {who}", ""]
        open_q = sum(first_hit(v, q["id"], field) == "?" for v in runs for q in qs)
        if open_q:
            out += [f"**{open_q} variant x query pairs not settled (an unjudged clip before any hit): "
                    "counted as misses, marked ? below.**", ""]
        groups = [("all", qs)]
        for cat in sorted({q["category"] for q in qs}):
            groups.append((cat, [q for q in qs if q["category"] == cat]))
        for tag in sorted({t for q in qs for t in q.get("tags") or []}):
            groups.append((f"tag:{tag}", [q for q in qs if tag in (q.get("tags") or [])]))
        out += [f"### Queries with a hit in top {args.depth} (mean reciprocal rank of first hit)", "",
                "| group | n | " + " | ".join(runs) + " |", "|---|---|" + "---|" * len(runs)]
        for name, g in groups:
            cells = []
            for v in runs:
                ranks = [first_hit(v, q["id"], field) for q in g]
                ranks = [r for r in ranks if isinstance(r, int)]
                cells.append(f"{len(ranks)} ({sum(1 / r for r in ranks) / len(g):.2f})")
            out.append(f"| {name} | {len(g)} | " + " | ".join(cells) + " |")
        out += ["", f"### Rank of first hit per query (- = none in top {args.depth})", "",
                "| query | cat | tags | " + " | ".join(runs) + " |", "|---|---|---|" + "---|" * len(runs)]
        for q in qs:
            cells = [str(first_hit(v, q["id"], field) or "-") for v in runs]
            out.append(f"| {q['id']} {q['text'][:50]} | {q['category']} | {','.join(q.get('tags') or [])} | "
                       + " | ".join(cells) + " |")
        dead = [q["id"] for q in qs if all(first_hit(v, q["id"], field) is None for v in runs)]
        if dead:
            out += ["", f"No variant hits: {', '.join(dead)}. Retrieval failure or a wrong query: "
                    "check the query itself before reading anything into these."]
        return out + [""]

    clips = [c for cl in pool.values() for c in cl]
    lines = ["# Direction probe report (private)", "",
             f"{len(qs)} agent-written queries, {len(runs)} variants, top {args.depth}. "
             "Directional only: few queries, famous-moment bias, one judge per section.", ""]
    if any(c.get("verdict") is not None for c in clips):
        lines += section("verdict", "the user")
    if any(c.get("ai") is not None for c in clips):
        lines += section("ai", "a local VLM (Qwen3-VL, 4-bit): a proxy, not ground truth")
    both = [c for c in clips if c.get("verdict") is not None and c.get("ai") is not None]
    if both:
        tp = sum(c["verdict"] and c["ai"] for c in both)
        fp = sum(not c["verdict"] and c["ai"] for c in both)
        fn = sum(c["verdict"] and not c["ai"] for c in both)
        agree = sum(c["verdict"] == c["ai"] for c in both)
        lines += ["## AI judge vs user", "",
                  f"{len(both)} clips judged by both: agree {agree}/{len(both)}; "
                  f"AI said yes where the user said no: {fp}; AI said no where the user said yes: {fn}; "
                  f"both yes: {tp}.", ""]
    lines += ["## Top-1 lands in the expected item", "", "| variant | top-1 in expected item |", "|---|---|"]
    for v in runs:
        ok = sum(1 for q in qs if runs[v].get(q["id"]) and runs[v][q["id"]][0]["item"] == q.get("item"))
        lines.append(f"| {v} | {ok}/{len(qs)} |")
    (out("report.md")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("frames")
    f.add_argument("--model", choices=list(IMAGE_MODELS), default="b16")
    f.add_argument("--batch", type=int, default=64)
    sub.add_parser("subs")
    sub.add_parser("search")
    p = sub.add_parser("pool")
    p.add_argument("--seed", type=int, default=20261220)
    p.add_argument("--depth", type=int, default=TOP_K, help="pool each variant's top N")
    j = sub.add_parser("judge")
    j.add_argument("--depth", type=int, default=5, help="judge each variant's top N (5 first, then 10)")
    j.add_argument("--length", type=float, default=8.0)
    j.add_argument("--lead", type=float, default=2.0, help="start this many seconds before the hit")
    a = sub.add_parser("aijudge")
    a.add_argument("--depth", type=int, default=TOP_K)
    a.add_argument("--cut", action="store_true", help="skip clips past each variant's first AI hit")
    a.add_argument("--vlm", choices=list(VLMS), default="4b")
    a.add_argument("--width", type=int, default=448, help="frame width fed to the VLM")
    a.add_argument("--reset", action="store_true", help="clear earlier AI verdicts first")
    a.add_argument("--max-temp", type=int, default=85, help="stop (resumable) at this GPU temperature")
    a.add_argument("--max-mem", type=int, default=7400, help="stop at this GPU MiB (8 GB card spills past it)")
    a.add_argument("--max-minutes", type=float, default=90)
    lt = sub.add_parser("latency")
    lt.add_argument("--threads", type=int, default=0, help="torch CPU threads (0 = default)")
    rp = sub.add_parser("report")
    rp.add_argument("--depth", type=int, default=TOP_K)
    args = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not on PATH")
    return {"frames": cmd_frames, "subs": cmd_subs, "search": cmd_search, "pool": cmd_pool,
            "judge": cmd_judge, "aijudge": cmd_aijudge, "latency": cmd_latency,
            "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
