# Eval query-set tooling

Helpers for writing and labelling the v1 query set ([ADR-004](../../docs/arch/ADR-004-evaluation-plan.md)). The data (corpus map, queries, labels, rubric) lives in `docs/private/eval/`, which is gitignored. Only the hashes of the frozen files are committed, in `docs/eval/frozen-hashes.txt`.

Needs Python 3 with PyYAML, ffmpeg, and [mpv](https://mpv.io) on `PATH`.

## Workflow

1. Set `root:` in `docs/private/eval/corpus.yaml`. Run `python tools/eval/evaltool.py locate` and copy each item's path into its `file:` field.
2. Write a query in `docs/private/eval/queries.yaml` before seeing any system output. For ideas, `docs/private/eval/hints.md` lists agent-suggested scenes. Write the wording yourself, and add `hint: true` to any query a hint prompted (ADR-004).
3. Label it: `python tools/eval/evaltool.py play <item-id>`, then in mpv:
   - **F2** / **F3** mark the span start and end. **Shift+F2** / **Shift+F3** mark the Scene.
   - **F4** clears a pending start.
   - Pause and press `.` / `,` to step one frame for exact edges.
   - Each mark is appended to `docs/private/eval/marks.yaml`.
4. Run `python tools/eval/evaltool.py marks` to print the latest marks as `spans:` lines to paste into the query.
5. Run `python tools/eval/evaltool.py validate` to check the fields and see the category, answer-type and origin mix, plus labelling time from `label_minutes`.

## Trial, then freeze

- **Timing:** record `label_minutes` on each of the 10 trial queries. `validate` projects the total for 100 queries.
- **Relabel (a few days later, blind):** `relabel` lists the labelled single-answer queries (text and item, no times) in shuffled order. `relabel <qid>` opens that item at 0:00 in mpv. Find the moment and mark it with F2/F3 as before. The marks go to `docs/private/eval/relabel-marks.yaml`, so the original times in `queries.yaml` and `marks.yaml` stay out of sight: don't open those files until `agreement` has run. To redo a mark, delete its line in `relabel-marks.yaml`. Then run `agreement`, which compares the first start and last end of each moment. If the median start difference is over 3 s, widen the tolerance per ADR-004.
- **Letterbox check:** `cropdetect <item-id>...` samples each file at six points.
- **Split:** `split` writes `split.yaml` with 70 dev / 30 test, stratified by answer type, category and origin, with `group`s kept together.
- **Freeze:** `freeze` validates, then writes the SHA-256 of `queries.yaml`, `split.yaml` and `rubric.md` to `docs/eval/frozen-hashes.txt`. Commit that file and copy `docs/private/eval/` to the NAS.
