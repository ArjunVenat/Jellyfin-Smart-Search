"""Direction probe (throwaway prototype, not production code).

Indexes a few probe items (listed in docs/private/probe/items.yaml, never in this repo) with
several retrieval variants, pools their top results blind, lets a human judge each clip in mpv,
and reports per variant. Directional only; decisions stay with the ADR-004 eval.

  python probe.py frames --model b16      # decode a frame every 2 s, embed (GPU)
  python probe.py frames --model so400m
  python probe.py subs                    # subtitle windows: BM25 + dense embeddings
  python probe.py search                  # every query through every variant -> runs.json
  python probe.py pool                    # dedupe + shuffle top 10s -> pool.yaml (variants hidden)
  python probe.py judge                   # run in your own terminal: mpv + y/n, resumable
  python probe.py report                  # -> docs/private/probe/report.md

Media, frames and subtitle text stay on this machine; nothing here is uploaded.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import subprocess
import sys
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
    cfg = load_yaml(PRIVATE / "items.yaml")
    root = Path(cfg["root"])
    return [{**it, "path": root / it["file"], "subs_path": root / it["subs"]} for it in cfg["items"]]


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
    """Sliding windows of `size` consecutive cues, stride 1; timestamp = first cue's start."""
    return [{"start": cues[i]["start"], "text": " ".join(c["text"] for c in cues[i:i + size])}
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

def nms(cands: list[tuple[float, str, float]], k: int = TOP_K) -> list[dict]:
    """cands: (score, item, t). Keep the best, drop others within NMS_S in the same item."""
    picked: list[dict] = []
    for score, item, t in sorted(cands, key=lambda c: -c[0]):
        if any(p["item"] == item and abs(p["t"] - t) < NMS_S for p in picked):
            continue
        picked.append({"item": item, "t": round(t, 2), "score": float(score)})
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
            wins.append((it["id"], w["start"], w["text"]))
            dense.append(e)
    bm25 = BM25Okapi([tokens(w[2]) or ["_"] for w in wins])  # one index over all items
    dense = np.stack(dense)
    bm, de = [], []
    for qi, q in enumerate(qs):
        s = bm25.get_scores(tokens(q["text"]))
        bm.append([(s[j], wins[j][0], wins[j][1]) for j in np.argsort(-s)[:400] if s[j] > 0])
        d = dense @ qv[qi]
        de.append([(d[j], wins[j][0], wins[j][1]) for j in np.argsort(-d)[:400]])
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
                when[key] = (rank, r["t"])
    return nms([(s, key[0], when[key][1]) for key, s in score.items()])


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
    (PRIVATE / "runs.json").write_text(json.dumps(runs, indent=1), encoding="utf-8")
    print(f"runs.json: {len(runs)} variants x {len(qs)} queries")
    return 0


# --------------------------------------------------------------------------- pool / judge

def cmd_pool(args) -> int:
    runs = json.loads((PRIVATE / "runs.json").read_text(encoding="utf-8"))
    old = {}
    if (PRIVATE / "pool.yaml").exists():  # keep earlier verdicts if re-pooling
        for qid, clips in (load_yaml(PRIVATE / "pool.yaml") or {}).items():
            for c in clips:
                if c.get("verdict") is not None:
                    old[(qid, c["item"], c["t"])] = c["verdict"]
    rng = random.Random(args.seed)
    pool = {}
    for q in queries():
        clips: list[dict] = []
        for v in runs.values():
            for r in v.get(q["id"], [])[:args.depth]:
                if not any(c["item"] == r["item"] and abs(c["t"] - r["t"]) < POOL_MERGE_S for c in clips):
                    clips.append({"item": r["item"], "t": r["t"]})
        rng.shuffle(clips)
        for c in clips:
            c["verdict"] = old.get((q["id"], c["item"], c["t"]))
        pool[q["id"]] = clips
    (PRIVATE / "pool.yaml").write_text(yaml.safe_dump(pool, sort_keys=False), encoding="utf-8")
    print(f"pool.yaml: {sum(len(c) for c in pool.values())} clips to judge over {len(pool)} queries")
    return 0


def cmd_judge(args) -> int:
    path = PRIVATE / "pool.yaml"
    pool = load_yaml(path)
    qs = {q["id"]: q for q in queries()}
    paths = {it["id"]: it["path"] for it in items()}
    mpv = find_mpv()
    todo = [(qid, c) for qid, clips in pool.items() for c in clips if c["verdict"] is None]
    print(f"{len(todo)} clips left. Each plays ~{args.length}s and closes (q in mpv closes early).\n"
          "Answer y = it shows/says what the query asks, n = not, r = replay, "
          "l = replay 30 s, s = skip for now, q = save and quit.\n")
    prev_q = None
    for n, (qid, c) in enumerate(todo, 1):
        if qid != prev_q:
            print(f"\n=== {qid}: {qs[qid]['text']}")
            prev_q = qid
        length = args.length
        while True:
            start = max(0.0, c["t"] - args.lead)
            subprocess.call([mpv, f"--start={start}", f"--end={start + length}", "--force-window",
                             "--really-quiet", f"--title={qid}: {qs[qid]['text']}",
                             f"--osd-playing-msg={qs[qid]['text']}", "--osd-duration=4000",
                             str(paths[c["item"]])])
            ans = input(f"[{n}/{len(todo)}] y/n/r/l/s/q? ").strip().lower()[:1]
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
            path.write_text(yaml.safe_dump(pool, sort_keys=False), encoding="utf-8")
    left = sum(c["verdict"] is None for clips in pool.values() for c in clips)
    print(f"saved. {left} clips left.")
    return 0


# --------------------------------------------------------------------------- report

def cmd_report(args) -> int:
    runs = json.loads((PRIVATE / "runs.json").read_text(encoding="utf-8"))
    runs = {v: {q: r[:args.depth] for q, r in rs.items()} for v, rs in runs.items()}
    pool = load_yaml(PRIVATE / "pool.yaml")
    qs = queries()

    def verdict(qid, r):
        for c in pool.get(qid, []):
            if c["item"] == r["item"] and abs(c["t"] - r["t"]) < POOL_MERGE_S:
                return c["verdict"]
        return None

    def first_hit(v, qid):
        for rank, r in enumerate(runs[v].get(qid, []), 1):
            if verdict(qid, r):
                return rank
        return None

    unjudged = sum(c["verdict"] is None for clips in pool.values() for c in clips)
    lines = ["# Direction probe report (private)", "",
             f"{len(qs)} agent-written queries, {len(runs)} variants, top {args.depth}. "
             "Directional only: few queries, famous-moment bias, one judge.", ""]
    if unjudged:
        lines += [f"**{unjudged} pooled clips still unjudged: counted as misses.**", ""]
    groups = [("all", qs)]
    for cat in sorted({q["category"] for q in qs}):
        groups.append((cat, [q for q in qs if q["category"] == cat]))
    for tag in sorted({t for q in qs for t in q.get("tags") or []}):
        groups.append((f"tag:{tag}", [q for q in qs if tag in (q.get("tags") or [])]))
    lines += ["## Hits in top N (and mean reciprocal rank of first hit)", "",
              "| group | n | " + " | ".join(runs) + " |", "|---|---|" + "---|" * len(runs)]
    for name, g in groups:
        cells = []
        for v in runs:
            ranks = [first_hit(v, q["id"]) for q in g]
            mrr = sum(1 / r for r in ranks if r) / len(g)
            cells.append(f"{sum(r is not None for r in ranks)} ({mrr:.2f})")
        lines.append(f"| {name} | {len(g)} | " + " | ".join(cells) + " |")
    lines += ["", "## Rank of first hit per query (- = none in top N)", "",
              "| query | cat | tags | " + " | ".join(runs) + " |", "|---|---|---|" + "---|" * len(runs)]
    for q in qs:
        cells = [str(first_hit(v, q["id"]) or "-") for v in runs]
        lines.append(f"| {q['id']} {q['text'][:50]} | {q['category']} | {','.join(q.get('tags') or [])} | "
                     + " | ".join(cells) + " |")
    lines += ["", "## Top-1 lands in the expected item", "",
              "| variant | top-1 in expected item |", "|---|---|"]
    for v in runs:
        ok = sum(1 for q in qs if runs[v].get(q["id"]) and runs[v][q["id"]][0]["item"] == q.get("item"))
        lines.append(f"| {v} | {ok}/{len(qs)} |")
    (PRIVATE / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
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
    p.add_argument("--depth", type=int, default=TOP_K, help="pool each variant's top N (judge 5 first, then 10)")
    j = sub.add_parser("judge")
    j.add_argument("--length", type=float, default=8.0)
    j.add_argument("--lead", type=float, default=2.0, help="start this many seconds before the hit")
    rp = sub.add_parser("report")
    rp.add_argument("--depth", type=int, default=TOP_K)
    args = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not on PATH")
    return {"frames": cmd_frames, "subs": cmd_subs, "search": cmd_search, "pool": cmd_pool,
            "judge": cmd_judge, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
