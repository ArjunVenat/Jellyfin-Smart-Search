"""Helpers for writing, labelling, splitting and freezing the v1 query set (ADR-004).

The data lives in docs/private/eval/ (gitignored). This script holds no library facts.

  python tools/eval/evaltool.py validate             check queries.yaml, print the mix
  python tools/eval/evaltool.py locate               suggest corpus file paths under root
  python tools/eval/evaltool.py play <item-id>       open an item in mpv with the mark script
  python tools/eval/evaltool.py marks [-n N]         show recent marks as span snippets
  python tools/eval/evaltool.py cropdetect <id>...   sample letterbox bars with ffmpeg
  python tools/eval/evaltool.py relabel [<qid>]      blind relabel: list queries, or mark one
  python tools/eval/evaltool.py agreement            compare relabel marks with queries.yaml
  python tools/eval/evaltool.py split [--seed S]     write split.yaml (70 dev / 30 test)
  python tools/eval/evaltool.py freeze               hash the frozen files into docs/eval/
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
EVAL = REPO / "docs" / "private" / "eval"
QUERIES = EVAL / "queries.yaml"
CORPUS = EVAL / "corpus.yaml"
MARKS = EVAL / "marks.yaml"
RELABEL_MARKS = EVAL / "relabel-marks.yaml"
SPLIT = EVAL / "split.yaml"
RUBRIC = EVAL / "rubric.md"
HASHES = REPO / "docs" / "eval" / "frozen-hashes.txt"
MARK_LUA = Path(__file__).resolve().parent / "mark.lua"

ANSWERS = {"single", "many"}
CATEGORIES = {"object", "action", "setting", "dialogue", "composite"}
TAGS = {"dark", "letterboxed", "animated"}
ORIGINS = {"memory", "viewing"}
LEAD_TOLERANCE_S = 3.0
VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".webm"}


def load(path: Path):
    if not path.exists():
        sys.exit(f"missing {path.relative_to(REPO)}")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def seconds(v) -> float:
    """Accept seconds as a number, or "H:MM:SS.s" / "MM:SS.s" as a string."""
    if isinstance(v, (int, float)):  # YAML 1.1 also turns unquoted 1:02:03 into 3723
        return float(v)
    parts = [float(p) for p in str(v).strip().split(":")]
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def fmt(t: float) -> str:
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def corpus_items() -> dict:
    return {it["id"]: it for it in load(CORPUS).get("items", [])}


# --------------------------------------------------------------------------- validate

def check(queries: list, items: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    seen = set()
    for i, q in enumerate(queries):
        qid = q.get("id") or f"#{i + 1}"
        err = lambda msg: errors.append(f"{qid}: {msg}")
        if qid in seen:
            err("duplicate id")
        seen.add(qid)
        if not str(q.get("text", "")).strip():
            err("empty text")
        if q.get("answer") not in ANSWERS:
            err(f"answer must be one of {sorted(ANSWERS)}")
        if q.get("category") not in CATEGORIES:
            err(f"category must be one of {sorted(CATEGORIES)}")
        if q.get("origin") not in ORIGINS:
            err(f"origin must be one of {sorted(ORIGINS)}")
        bad_tags = set(q.get("tags") or []) - TAGS
        if bad_tags:
            err(f"unknown tags {sorted(bad_tags)}")
        spans = q.get("spans") or []
        if q.get("answer") == "single" and not spans:
            err("single-answer query has no spans")
        if q.get("answer") == "many" and spans:
            warnings.append(f"{qid}: many-answer spans come from pooling, not now; ignored")
        if len(spans) > 1:
            warnings.append(f"{qid}: {len(spans)} spans; is it really single-answer?")
        anchor = q.get("anchor") or []
        if anchor and q.get("answer") != "many":
            err("anchor is for many-answer queries only")
        for s in spans + anchor:
            if s.get("item") not in items:
                err(f"span item {s.get('item')!r} not in corpus.yaml")
            try:
                a, b = seconds(s["start"]), seconds(s["end"])
            except (KeyError, ValueError):
                err("span needs start and end times")
                continue
            if b <= a:
                err(f"span end {fmt(b)} is not after start {fmt(a)}")
            if "scene" in s:
                sa, sb = (seconds(x) for x in s["scene"])
                if not (sa <= a and b <= sb):
                    warnings.append(f"{qid}: scene {fmt(sa)}-{fmt(sb)} does not contain the span")
    return errors, warnings


def cmd_validate(_args) -> int:
    queries = load(QUERIES).get("queries") or []
    errors, warnings = check(queries, corpus_items())
    for w in warnings:
        print("warn ", w)
    for e in errors:
        print("ERROR", e)
    n = len(queries)
    print(f"\n{n} queries, {len(errors)} errors, {len(warnings)} warnings")
    if n:
        for field in ("answer", "category", "origin"):
            c = collections.Counter(q.get(field) for q in queries)
            print(f"  {field:9}", ", ".join(f"{k} {v}" for k, v in sorted(c.items(), key=str)))
        tags = collections.Counter(t for q in queries for t in q.get("tags") or [])
        print("  tags     ", ", ".join(f"{k} {v}" for k, v in sorted(tags.items())) or "-")
        hinted = sum(bool(q.get("hint")) for q in queries)
        print(f"  hinted    {hinted} of {n} prompted by agent hints (hints.md)")
        action = sum(q.get("category") == "action" for q in queries) / n
        if n >= 20 and not 0.18 <= action <= 0.32:
            print(f"  note: action/motion is {action:.0%}; ADR-004 aims for about 25%")
        mins = [q["label_minutes"] for q in queries if q.get("label_minutes") is not None]
        if mins:
            print(f"  labelling: {sum(mins):.0f} min over {len(mins)} queries, "
                  f"median {statistics.median(mins):.1f} min/query "
                  f"-> 70 single-answer labels ~ {statistics.median(mins) * 70 / 60:.1f} h, "
                  f"42 (the 60-query fallback) ~ {statistics.median(mins) * 42 / 60:.1f} h")
    return 1 if errors else 0


# --------------------------------------------------------------------------- corpus helpers

def cmd_locate(_args) -> int:
    corpus = load(CORPUS)
    root = Path(corpus.get("root") or "")
    if not root.is_dir():
        sys.exit(f"root {root!s} is not a reachable folder; set `root:` in corpus.yaml")
    files = [p for p in root.rglob("*") if p.suffix.lower() in VIDEO_EXT]
    norm = lambda s: set(re.findall(r"[a-z0-9]+", s.lower()))
    for it in corpus.get("items", []):
        if it.get("file"):
            continue
        want = norm(it.get("match") or it.get("title", ""))
        scored = sorted(((len(want & norm(str(p.relative_to(root)))), p) for p in files),
                        key=lambda x: -x[0])[:3]
        print(f"{it['id']}:")
        for score, p in scored:
            if score:
                print(f"    {score}  {p.relative_to(root).as_posix()}")
    return 0


def item_path(item_id: str) -> Path:
    corpus = load(CORPUS)
    it = next((i for i in corpus.get("items", []) if i["id"] == item_id), None)
    if not it:
        sys.exit(f"{item_id!r} not in corpus.yaml")
    if not it.get("file"):
        sys.exit(f"{item_id}: no `file:` yet (run `locate`)")
    return Path(corpus["root"]) / it["file"]


def find_mpv() -> str:
    """$MPV, then PATH, then the Windows installer's default folder."""
    for cand in (os.environ.get("MPV"), shutil.which("mpv"),
                 r"C:\Program Files\MPV Player\mpv.exe"):
        if cand and Path(cand).exists():
            return cand
    sys.exit("mpv not found: put it on PATH or set MPV to mpv.exe")


def mpv(item_id: str, mark_file: Path, query: str = "", extra: list[str] = ()) -> int:
    opts = f"mark-file={mark_file.as_posix()},mark-item={item_id}"
    if query:
        opts += f",mark-query={query}"
    return subprocess.call([find_mpv(), f"--script={MARK_LUA}", f"--script-opts={opts}",
                            "--osd-fractions", *extra, str(item_path(item_id))])


def cmd_play(args) -> int:
    return mpv(args.item, MARKS, extra=[f"--start={args.start}"] if args.start else [])


def cmd_marks(args) -> int:
    marks = yaml.safe_load(MARKS.read_text(encoding="utf-8")) if MARKS.exists() else None
    for m in (marks or [])[-args.n:]:
        print(f"# {m['kind']} marked {m['wall']}")
        if m["kind"] == "span":
            print(f"- {{item: {m['item']}, start: \"{m['start']}\", end: \"{m['end']}\"}}")
        else:
            print(f"  scene: [\"{m['start']}\", \"{m['end']}\"]")
    return 0


def cmd_cropdetect(args) -> int:
    for item_id in args.items:
        path = item_path(item_id)
        dur = float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
             str(path)], text=True).strip())
        crops = collections.Counter()
        for frac in (0.1, 0.25, 0.4, 0.55, 0.7, 0.85):
            out = subprocess.run(
                ["ffmpeg", "-hide_banner", "-ss", str(dur * frac), "-i", str(path), "-t", "3",
                 "-vf", "cropdetect=limit=0.094:round=2:reset=0", "-an", "-sn", "-f", "null", "-"],
                capture_output=True, text=True).stderr
            found = re.findall(r"crop=(\d+:\d+:\d+:\d+)", out)
            if found:
                crops[found[-1]] += 1
        print(f"{item_id}: " + ", ".join(f"{c} x{n}" for c, n in crops.most_common()))
    print("crop=w:h:x:y. A height below the stored height means letterbox bars at those points.")
    return 0


# --------------------------------------------------------------------------- blind relabel
# The relabel never shows the original times: marks go to relabel-marks.yaml (not marks.yaml),
# the list prints text and item only, and mpv starts at 0:00 without resuming a saved position.

def relabel_targets() -> list[dict]:
    """Labelled single-answer queries, in a fixed shuffled order (not the order written)."""
    qs = [q for q in load(QUERIES).get("queries") or [] if q.get("answer") == "single" and q.get("spans")]
    random.Random(7).shuffle(qs)
    return qs


def relabel_marks() -> dict[str, list[dict]]:
    marks = yaml.safe_load(RELABEL_MARKS.read_text(encoding="utf-8")) if RELABEL_MARKS.exists() else None
    by_query = collections.defaultdict(list)
    for m in marks or []:
        if m.get("kind") == "span" and m.get("query"):
            by_query[m["query"]].append(m)
    return by_query


def cmd_relabel(args) -> int:
    targets = relabel_targets()
    done = relabel_marks()
    if not args.query:
        print("Blind relabel. Don't open queries.yaml or marks.yaml until `agreement` has run.\n")
        for q in targets:
            n = len(done.get(q["id"], []))
            status = f"{n} span(s) marked" if n else "to do"
            print(f"  {q['id']}  [{status:>16}]  {q['spans'][0]['item']:<14} {q['text']}")
        left = sum(q["id"] not in done for q in targets)
        print(f"\n{left} to do. Mark one: python tools/eval/evaltool.py relabel <qid>")
        print("Wrong mark? Delete its line in relabel-marks.yaml (it holds only your new times).")
        return 0
    q = next((q for q in targets if q["id"] == args.query), None)
    if not q:
        sys.exit(f"{args.query}: not a labelled single-answer query")
    item = q["spans"][0]["item"]
    print(f"{q['id']}: \"{q['text']}\" in {item}. Find it, F2 at the start, F3 at the end"
          " (two spans if the moment is split). Close mpv when done.")
    return mpv(item, RELABEL_MARKS, query=q["id"], extra=["--no-resume-playback"])


# --------------------------------------------------------------------------- relabel agreement

def cmd_agreement(_args) -> int:
    original = {q["id"]: q for q in load(QUERIES).get("queries") or []}
    relabelled = relabel_marks()
    if not relabelled:
        sys.exit(f"no relabel marks in {RELABEL_MARKS.relative_to(REPO)}; run `relabel` first")
    rows = []
    for qid, marks in sorted(relabelled.items()):
        q = original.get(qid)
        if not q or not q.get("spans"):
            print(f"skip {qid}: nothing to compare")
            continue
        old = sorted(q["spans"], key=lambda s: seconds(s["start"]))
        new = sorted(marks, key=lambda s: seconds(s["start"]))
        # Compare the moment's outer edges: first start (what the lead tolerance is about), last end.
        ds = seconds(new[0]["start"]) - seconds(old[0]["start"])
        de = seconds(new[-1]["end"]) - seconds(old[-1]["end"])
        rows.append((qid, ds, de))
        note = f"   ({len(old)} span(s) before, {len(new)} now)" if len(old) != len(new) else ""
        print(f"{qid}: start {ds:+6.2f} s   end {de:+6.2f} s{note}")
    if not rows:
        return 1
    abs_start = [abs(ds) for _, ds, _ in rows]
    med = statistics.median(abs_start)
    over = sum(x > LEAD_TOLERANCE_S for x in abs_start)
    print(f"\nmedian |start diff| {med:.2f} s; {over}/{len(rows)} over {LEAD_TOLERANCE_S:.0f} s")
    if med > LEAD_TOLERANCE_S:
        print(f"Starts usually differ by more than {LEAD_TOLERANCE_S:.0f} s: "
              "ADR-004 says widen the lead tolerance before freezing.")
    return 0


# --------------------------------------------------------------------------- split

def cmd_split(args) -> int:
    queries = load(QUERIES).get("queries") or []
    errors, _ = check(queries, corpus_items())
    if errors:
        sys.exit("fix validate errors first")
    groups = collections.defaultdict(list)  # same-moment queries stay on one side
    for q in queries:
        groups[q.get("group") or q["id"]].append(q)
    stratum = lambda q: (q["answer"], q["category"], q["origin"])
    total = collections.Counter(stratum(q) for q in queries)
    in_test = collections.Counter()
    test_target = round(len(queries) * args.test_share)
    keys = sorted(groups)
    random.Random(args.seed).shuffle(keys)
    test, dev = [], []
    for k in keys:
        members = groups[k]
        s = stratum(members[0])
        room = in_test[s] + len(members) <= round(total[s] * args.test_share) + 0.5
        if room and len(test) + len(members) <= test_target:
            test += members
            in_test.update(stratum(q) for q in members)
        else:
            dev += members
    out = {"seed": args.seed, "created": dt.date.today().isoformat(),
           "dev": sorted(q["id"] for q in dev), "test": sorted(q["id"] for q in test)}
    SPLIT.write_text(yaml.safe_dump(out, sort_keys=False), encoding="utf-8")
    print(f"dev {len(dev)}, test {len(test)} -> {SPLIT.relative_to(REPO)}")
    for name, part in (("dev", dev), ("test", test)):
        c = collections.Counter((q["answer"], q["category"]) for q in part)
        print(f"  {name:4}", ", ".join(f"{a}/{b} {n}" for (a, b), n in sorted(c.items())))
    return 0


# --------------------------------------------------------------------------- freeze

def cmd_freeze(_args) -> int:
    if cmd_validate(None):
        sys.exit("not frozen: validate has errors")
    files = [QUERIES, SPLIT, RUBRIC]
    missing = [f.name for f in files if not f.exists()]
    if missing:
        sys.exit(f"not frozen: missing {missing}")
    lines = [f"# Frozen v1 eval files (ADR-004), {dt.date.today().isoformat()}.",
             "# The files are private; these hashes show any later change.", ""]
    for f in files:
        lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}")
    HASHES.parent.mkdir(parents=True, exist_ok=True)
    HASHES.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nwrote {HASHES.relative_to(REPO)}; copy docs/private/eval/ to the NAS too")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate").set_defaults(fn=cmd_validate)
    sub.add_parser("locate").set_defaults(fn=cmd_locate)
    p = sub.add_parser("play"); p.add_argument("item")
    p.add_argument("--start", help="jump to a time first, e.g. 1:02:00")
    p.set_defaults(fn=cmd_play)
    p = sub.add_parser("marks"); p.add_argument("-n", type=int, default=10); p.set_defaults(fn=cmd_marks)
    p = sub.add_parser("cropdetect"); p.add_argument("items", nargs="+"); p.set_defaults(fn=cmd_cropdetect)
    p = sub.add_parser("relabel"); p.add_argument("query", nargs="?"); p.set_defaults(fn=cmd_relabel)
    sub.add_parser("agreement").set_defaults(fn=cmd_agreement)
    p = sub.add_parser("split")
    p.add_argument("--seed", type=int, default=2026)
    p.add_argument("--test-share", type=float, default=0.3)
    p.set_defaults(fn=cmd_split)
    sub.add_parser("freeze").set_defaults(fn=cmd_freeze)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
