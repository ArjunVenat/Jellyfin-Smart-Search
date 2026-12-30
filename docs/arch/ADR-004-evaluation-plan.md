# ADR-004: Evaluation Plan and Success Metrics

- **Status:** Accepted
- **Tracking issue:** [Evaluation plan and success metrics](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/6)
- **Date opened:** 2026-11-23
- **Date decided:** 2026-12-14
- **Amended:** 2026-12-23 and 2026-12-24, before any system ran on the eval set: MRR@10 decides every comparison and v1 success, Precision@10 is scored before grouping, variety is measured, and query routing is a candidate ([Which metric decides ranking changes](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/17))
- **D15 row:** 4
- **Scope change:** 2026-12-28, v1 is quote search over subtitles, so v1 uses the quote suite described in **What v1 uses**, which also replaces **Success for v1**. The rest of this plan applies when frame search is added after v1.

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

## What v1 uses

Added 2026-12-28 and replaced the same day, before the suite below ran. v1 searches **quotes in subtitles only**, so the full comparison below waits for frame search. The first version of this section relied on seven dialogue queries with no pass mark, which could not show whether quote search is good enough.

**The quote suite:**

1. **Generated quotes, about 2,000:** lines sampled from films and episodes, SRT and ASS, typed exactly or with generated errors (a typo, wrong words, a missing word, half a line, expanded contractions, very short lines).
2. **Real misquotes:** 30 common misquotes of titles in the library, 12 from episodes, chosen by the agent (the user decided this on 2026-12-28 instead of typing 30 from memory). Three use wording from published lists; most are the agent's own wording. They test whether generated errors resemble real ones. A misquote counts as right only in the intended title; where that title is not in the library, the right outcome is no confident answer. Well-known misquotes are reported separately and do not count towards the 30.
3. **Absent quotes:** lines nobody says in the indexed library. Reported: how often search answers anyway, and how often without the "No exact match" label (best score 0.75 or more).
4. **Rival methods:** plain BM25 and exact phrase search, on the same queries. The search method must beat plain BM25 on MRR@10 (paired bootstrap, 95% interval above zero), or the simpler one is used.
5. **Whole-system checks:** library access, watch progress, playback start, and speed on a worker node.

**What counts as right:** a returned Moment within 10 s of a place where the intended words are said, in any Media item, because search cannot know which one was meant. How often the exact sampled Moment came first is reported too. Code decides this; there is no AI judge.

**Split:** by series or film, into a tuning set and a locked test set. The search may be changed only on the tuning set. The test queries are frozen, their SHA-256 hash is committed, and the test runs once. The media items reserved for the frame-search eval are never sampled.

**v1 passes only if all of these hold on the locked test set:**

| Check | Pass mark |
|---|---|
| Exact lines | 98% right first |
| One typo, one wrong word, one missing word (each) | 95% in the top 3 |
| The 30 common misquotes | 24 in the top 3 |
| Library access and watch progress | No failures |
| Speed on a worker node, whole-library index, while transcoding | p95 at most 500 ms |

A failed mark means the search is fixed, not the mark lowered. A repaired search needs a fresh locked set.

- **Limits:** the films were already used in earlier prototype tests, though only totals were looked at. Thirty misquotes can expose a large failure, not separate close options. One library. The misquotes do not test how the user misremembers lines.
- **Queries written earlier** for the full plan are kept, unfrozen. If frame search is later compared by this plan, results the user has seen by then must not shape new queries.

## Decision Rule

This ADR is the rule for the others. Its own choice was made by reasoning, not measurement. The one place it checks itself is the labelling trial (see **Queries and labels**): if the user's own relabelled starts usually differ by more than 3 s, the tolerance is widened before anything is frozen.

## Experiment and Evidence

None run yet. The 10-query labelling trial, which times labelling and checks label consistency, is the first step of the query-set task.

## Decision

Option C, with the following plan.

### What counts as a hit

**Amended 2026-12-28 (user's decision):** for scene search, a result is right if **the moment shows what was asked for**. It does not have to be the exact scene the searcher had in mind. So for every visual query, a result outside the Labelled span
also counts if it meets the relevance rubric below; being marked wrong only for being a different scene is a fault of the test. Dialogue queries are unchanged. This means results of visual single-answer queries need judging too, which the plan below does not yet
allow for. Settle how (who judges, how many, and the 70/30 mix) before anything is frozen.

- **Single-answer queries:** a returned Moment is a hit if its timestamp is inside the **Labelled span**, or up to **3 s before** its start. Only the first result in a span counts; later results in the same span count as misses.
- **Labelled span:** the stretch where landing would satisfy the searcher. For visual queries, from when what is described first becomes visible to when it stops. For dialogue queries, the whole exchange containing the line, from its first turn to its last, so a slightly misremembered quote still lands at the start of the conversation. Gaps under 5 s are joined. (Dialogue rule added 2026-12-14 during the labelling trial, before any system ran.)
- **Diagnostics, reported but not deciding:** right Media item; ~~same **Scene**~~ (dropped in the labelling trial, 2026-12-14: Scene bounds were skipped in practice and not worth the labelling time); the start offset from the span.
- **Many-answer queries:** each result is judged yes/no against a written rubric. Two results inside the same span count once.
- Long Segments must return their best-matching frame as the timestamp, not the Segment's start. (Input to the Retrieval approach ticket.)

### Metrics

- **The ranked list** for single-answer queries is the first 10 Moments **in the order the UI shows them** (grouped by Media item, per ADR-003). For many-answer queries it is the first 10 **before grouping**: the UI shows about 3 Moments per Media item, so a query answered by a single title could never score above about 3 of 10. The other order is reported as a diagnostic for both: the gap shows whether grouping hides correct hits.
- **Single-answer: MRR@10 decides every comparison**, always between full pipelines (query in, ranked list out). Recall@10 is a guardrail (see **Comparing two options**). Also reported: top-1 accuracy, right-Media-item rate, start offset.
  - Why not Recall@10 (amended 2026-12-24): it cannot see order inside the top 10. In a [direction probe](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/10#issuecomment-8019291565) outside the eval corpus, plain fusion found more in the top 10 than frames alone (37 against 30 of 40) but put far fewer right results first (7 against 21). Recall@10 alone would have adopted it. The 2026-12-23 split, with Recall@10 deciding what gets found and MRR@10 deciding order, had this flaw and is withdrawn.
- **Many-answer: Precision@10** (distinct hits). Recall cannot be measured here: the full set of right answers is unknown.
- **Many-answer variety:** the number of different Media items with at least one correct Moment in the first 10 (before grouping). Someone browsing ("red car") wants to see matches they had not thought of, and Precision@10 scores several Moments from one film as highly as the same number from different films. It is measured only on **queries that span titles**: those whose judged pool, across all options, holds correct Moments in at least 2 Media items. It uses the same judgments, so it needs no extra labelling.
- **Per category:** every option is reported per query category as well as overall. Overall decides; per-category numbers (about 10–15 queries each) are directional.
- **Robustness:** each query gets one LLM-drafted paraphrase (from the query text only, checked by the user). The score drop on paraphrases is reported; paraphrases decide nothing and are not among the 100.

### Queries and labels

- **100 queries:** 70 single-answer, 30 many-answer. A 10-query trial is timed first; if labelling is too slow, cut to 60.
- **Categories:** visual object, action/motion (about 25%), setting, dialogue, composite. Dark, letterboxed, animated, **titled** (the query names the media item, e.g. a famous line followed by the film's title) and **described** (the query states what is meant or implied rather than what is literally seen or said, e.g. a gun that is never shown) are tags, not categories; the last two were added 2026-12-20, before any system ran. No mood queries. English only.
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

Every option is compared against: subtitle BM25; subtitle dense embedding; frames at 1 per second embedded with SigLIP 2 B/16 (amended 2026-12-24 from one every 2 s, so the baseline and the candidates share one frame index). The **best baseline** is the one with the highest dev single-answer MRR@10.

### Candidates

One comparison, in [Retrieval approach (ADR-001)](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/10), from simplest to most complex (added 2026-12-24):

1. The best baseline.
2. **Query routing:** dialogue queries go to subtitle search, everything else to frame search.
3. **Late fusion + a reranker.**

The frame model (SigLIP 2 B/16) and the rate (1 frame per second) are fixed defaults, not compared separately: the probe saw no reliable gap between the alternatives, and this eval could not detect a small one.

**Reopened by later evidence (2026-12-28, not decided):** 1 frame per 2 seconds scored the same with half the vectors, and a larger model did better on 4 titles ([evidence](../research/frame-sampling-evidence.md)). The prototype index uses 1 per 2 seconds plus one frame per otherwise skipped picture. The rate is now chosen provisionally in [ADR-005](ADR-005-frame-sampling.md). Settle both defaults before this eval runs.

### Comparing two options

- **The simpler or cheaper option is the default.** Another replaces it only if:
  1. a paired bootstrap (10,000 resamples, 95%) of the difference in dev single-answer MRR@10 gives an interval entirely above zero, **and**
  2. single-answer Recall@10, many-answer P@10 and dialogue Recall@10 each do not drop by more than 10 points (point estimates; the last two subsets are too small for a bootstrap verdict), **and**
  3. mean variety, on many-answer queries that span titles, does not drop by more than 20% (point estimate; few dev queries qualify, so this catches a large drop, not a subtle one).
- **The reranker must beat query routing by this rule**, not only the baselines, to justify a GPU at query time.
- **What the eval can detect:** with about 49 dev single-answer queries, only MRR@10 gaps of roughly **0.10–0.15** (Recall@10: 15–20 points) are detectable. Smaller real gains read as ties, and ties go to the simpler option. If the probe's gaps carried over, routing would beat frames alone about 95% of the time, but the reranker's lead over routing would be confirmed only about 30–55% of the time.

### Success for v1

The final pipeline beats the best baseline on dev single-answer **MRR@10** (paired bootstrap interval entirely above zero), its Recall@10 is no lower than that baseline's, and on the test set (run once) the MRR@10 difference points the same way. MRR@10 rewards both finding the Moment and putting it near the top. The test set confirms the direction, not significance. A numeric target (e.g. "MRR@10 ≥ X") is set after the baselines run and before any candidate runs, and is recorded here. Action/motion is reported with no pass mark.

## Consequences

- Retrieval approach (ADR-001), which now includes the Search unit and Embedding model choice questions, can't be decided until the query set is labelled, not just this plan.
- v1 is one pipeline behind one search box. Query routing may be a step inside it (amended 2026-12-24; it was ruled out unless a category clearly failed). Other specialist paths, such as region-level detection, still have to be justified by the per-category results.
- The plan can't tell apart options closer than the gaps above; the simpler-default rule decides those. A tie between routing and the reranker means routing, and no GPU at query time.
- Labelling time is the main cost and is measured in the trial before committing to 100 queries.

## Known Limitations / What Would Change This

- **Single labeller:** the labels reflect one person's sense of relevance. Self-agreement (κ) is the only check.
- **Small set:** about 49 single-answer dev queries; per-category results are directional only.
- **Pooling:** many-answer scores are only as complete as the pool; a correct result no option ever returned is invisible.
- If the trial shows labelling is much slower than expected, the set shrinks to 60 queries and the detectable gap grows. If self-agreement is below 0.8 even after the rubric is fixed, the many-answer metric becomes a diagnostic only.
