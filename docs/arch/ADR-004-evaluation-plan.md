# ADR-004: Evaluation Plan and Success Metrics

- **Status:** Accepted
- **Tracking issue:** [Evaluation plan and success metrics](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/6)
- **Date opened:** 2026-11-23
- **Date decided:** 2026-12-14
- **D15 row:** 4

## Context

Every v1 choice (the Segment, the embedding model, the retrieval approach) is to be decided by measurement, so the measurement has to be fixed first and fixed before any system output is seen. It is hard to reverse: once queries are labelled and the test set is frozen, changing what a hit means invalidates every result recorded so far.

Forces:

- **What the user sees** ([ADR-003](ADR-003-jellyfin-integration.md)): **Media items** ranked by their best **Moment**, each with up to about 3 Moments. A Moment is a point (item + timestamp), not a span.
- **Benchmarks don't fit directly** ([multimodal systems research](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/13)): they score predicted spans by temporal IoU. No benchmark surveyed scores a single timestamp against a tolerance. Their known biases (position priors, single-reference labels that undercount valid answers) apply here too.
- **One labeller, by hand:** the user writes and labels everything, so the set must be small, and the statistics must be honest about what a small set can show.
- **Privacy:** media, frames, and subtitles never leave the homelab. Titles stay out of public text.
- **Film is not web photos** ([model research](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/5)): dark scenes, letterboxing, and animation must be in the set.

## Options Considered

| Option | Pros | Cons | Cost (time / GPU / complexity) |
|---|---|---|---|
| A. Span IoU, as benchmarks do | Comparable to the literature | The system returns points, not spans; IoU is undefined for a point | Low |
| B. Point within ±N s of a labelled timestamp | Simple | ±30 s can land in a different scene; a single timestamp is ill-defined for anything that lasts | Low |
| **C. Point inside a Labelled span, with a small lead tolerance** | Matches what a Moment is; robust to long events | Labelling spans takes longer than points | Medium |
| D. No ground truth; an LLM judges results | Scales | A cloud judge would have to see frames (privacy); a local one is unvalidated and may share the retriever's blind spots | Medium |

For the judge, D was narrowed to a gated, local role (see Decision, **Judging**) rather than rejected outright.

## Decision Rule

This ADR is the rule for the others. Its own choice was made by reasoning, not measurement. The one place it checks itself is the labelling trial (see **Queries and labels**): if the user's own relabelled starts usually differ by more than 3 s, the tolerance is widened before anything is frozen.

## Experiment and Evidence

None run yet. The 10-query labelling trial, which times labelling and checks label consistency, is the first step of the query-set task.

## Decision

Option C, with the following plan.

### What counts as a hit

- **Single-answer queries:** a returned Moment is a hit if its timestamp is inside the **Labelled span**, or up to **3 s before** its start. Only the first result in a span counts; later results in the same span count as misses.
- **Labelled span:** the stretch where landing would satisfy the searcher. For visual queries, from when what is described first becomes visible to when it stops. For dialogue queries, the whole exchange containing the line, from its first turn to its last, so a slightly misremembered quote still lands at the start of the conversation. Gaps under 5 s are joined. (Dialogue rule added 2026-12-14 during the labelling trial, before any system ran.)
- **Diagnostics, reported but not deciding:** right Media item; ~~same **Scene**~~ (dropped in the labelling trial, 2026-12-14: Scene bounds were skipped in practice and not worth the labelling time); the start offset from the span.
- **Many-answer queries:** each result is judged yes/no against a written rubric. Two results inside the same span count once.
- Long Segments must return their best-matching frame as the timestamp, not the Segment's start. (Input to the Search unit ticket.)

### Metrics

- **The ranked list** is the first 10 Moments **in the order the UI shows them** (grouped by Media item, per ADR-003). The ungrouped top 10 is reported as a diagnostic: the gap shows whether grouping hides correct hits.
- **Single-answer: Recall@10 decides.** Also reported: MRR@10, right-Media-item rate, start offset.
- **Many-answer: Precision@10** (distinct hits). Recall cannot be measured here: the full set of right answers is unknown.
- **Per category:** every option is reported per query category as well as overall. Overall decides; per-category numbers (about 10–15 queries each) are directional.
- **Robustness:** each query gets one LLM-drafted paraphrase (from the query text only, checked by the user). The score drop on paraphrases is reported; paraphrases decide nothing and are not among the 100.

### Queries and labels

- **100 queries:** 70 single-answer, 30 many-answer. A 10-query trial is timed first; if labelling is too slow, cut to 60.
- **Categories:** visual object, action/motion (about 25%), setting, dialogue, composite. Dark, letterboxed, and animated are tags, not categories. No mood queries. English only.
- **Written by the user, before seeing any system output,** and never edited afterwards. Half written from memory, half after viewing (tagged). Character names only if they are said in the subtitles.
- **Agent hints** (added 2026-12-20, before any system ran, to speed up writing): the agent may suggest scenes to query (item, category, rough location; for dialogue, the scene but not the line), drawn from its own knowledge of the titles, never from media or system output. The user checks each hint against the video and always writes the query wording. Hinted queries are tagged `hint: true` and reported separately as a diagnostic; at most about half of the set comes from hints, so it still reflects how the user searches. Hints lean towards memorable scenes, which may be easier for models trained on web text.
- **Single-answer labels** are made with the queries. **Many-answer labels** come from pooling: the top 10 of every option, shuffled and with the source hidden, judged once; results from later options that were never judged are judged and the scores recomputed. Queries are frozen before pooling; only those judgments come after.
- **Consistency check:** the user relabels 10 queries a few days apart. If starts usually differ by more than 3 s, widen the tolerance before freezing.

### Judging

- A written yes/no **relevance rubric** is refined during the trial and frozen with the queries. General rule: what is described is visible or audible at the returned timestamp (within the hit tolerance). Per-category clauses: *object*: on screen, not just mentioned; *action*: in progress at the timestamp; *dialogue*: the line is spoken, close paraphrase counts; *composite*: every part present.
- **Self-agreement first:** the user rejudges about 100 of their own judgments a few days later. Below Cohen's κ 0.8, the rubric is fixed before anything else.
- **A local VLM judge** may extend the many-answer pools only. It is adopted only at κ ≥ 0.8 against the user on about 100 judgments, must not come from the same model family as any retriever under test, and is spot-checked on about 10% of its calls. Otherwise the user judges everything. There is no judge for single-answer queries. Choosing the judge model is a later task, off v1's critical path.

### Eval corpus

About 20 media items: roughly 8 movies and 12 episodes from 3–4 series. All have English text subtitles, covering SRT and ASS, embedded and sidecar. At least 2 animated, 2 dark-heavy, and 3 motion-heavy items, some letterboxed, and several similar episodes of one series (hard negatives). Titles are private.

### Split, freezing, and storage

- **70 dev / 30 test, split by query**, balanced by answer type, category, and memory/viewing. Queries about the same moment, and a query with its paraphrase, stay on one side.
- **Frozen before any system runs:** queries, split, single-answer labels, rubric. The test set is run **once**, at the end; its many-answer pool is judged then.
- **Storage:** the answer key lives in `docs/private/eval/` (gitignored) with a copy on the NAS. The SHA-256 hash of each frozen file is committed publicly, so any later change is visible.

### Baselines

Every option is compared against: subtitle BM25; subtitle dense embedding; frames every 2 s embedded with SigLIP 2 B/16. Late fusion is a candidate, not a baseline.

### Comparing two options

- **The simpler or cheaper option is the default.** Another replaces it only if:
  1. a paired bootstrap (10,000 resamples, 95%) of the difference in dev single-answer Recall@10 gives an interval entirely above zero, **and**
  2. many-answer P@10 and dialogue Recall@10 do not drop by more than 10 points (point estimates; those subsets are too small for a bootstrap verdict).
- With about 49 dev single-answer queries, only gaps of roughly **15–20 points** are detectable. Smaller real gains read as ties.

### Success for v1

The final pipeline beats the best baseline on dev under the rule above, and on the test set (run once) the difference points the same way. The test set confirms the direction, not significance. A numeric target (e.g. "Recall@10 ≥ X") is set after the baselines run and before any candidate runs, and is recorded here. Action/motion is reported with no pass mark.

## Consequences

- Search unit, Embedding model choice, and Retrieval approach (ADR-001) can't be decided until the query set is labelled, not just this plan.
- v1 runs one retrieval pipeline for every query. Per-category results are how a specialist path (query routing, region-level detection) would later justify itself.
- The plan can't tell apart options within about 15 points of each other; the simpler-default rule decides those.
- Labelling time is the main cost and is measured in the trial before committing to 100 queries.

## Known Limitations / What Would Change This

- **Single labeller:** the labels reflect one person's sense of relevance. Self-agreement (κ) is the only check.
- **Small set:** about 49 single-answer dev queries; per-category results are directional only.
- **Pooling:** many-answer scores are only as complete as the pool; a correct result no option ever returned is invisible.
- If the trial shows labelling is much slower than expected, the set shrinks to 60 queries and the detectable gap grows. If self-agreement is below 0.8 even after the rubric is fixed, the many-answer metric becomes a diagnostic only.
