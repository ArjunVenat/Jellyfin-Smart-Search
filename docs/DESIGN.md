# Jellyfin Smart Search: Design Doc

**Stage:** v0. Written before any code. Open questions are listed in D15.
<!-- v1: updated with baseline numbers. v2: final, with results. Update this line and the Changelog at each stage. -->

**Related docs:**
- [notes.md](notes.md): research notes and brainstorming. Not design.
- [arch/](arch/): Architecture Decision Records (ADRs), one per decision. Template: [ADR-000-template.md](arch/ADR-000-template.md).

<!--
How to use this doc:
- DESIGN.md says WHAT the system must do, HOW success is measured, and WHICH decisions are still open.
- When a decision is made, write an ADR in arch/ and link it from the D15 table. Don't argue the choice here.
- Anything that is "this technique does X" (not "this system needs X") goes in notes.md.
-->

---

## D1. Context and Problem

Jellyfin is a free and open source media server for sharing digital media files. It is analogous to a streaming service such as Netflix, but suited to a local media library. Users can import files they own into the media library.

<!-- TODO: What's broken today? (Jellyfin search covers titles and metadata only, not moments inside a video.) Who has the problem, and why is a timestamp worth more than a title? -->

## D2. Constraints

**Hardware**
- **GPU:** one laptop with an NVIDIA RTX 4060 Laptop GPU (8 GB VRAM). This is the only GPU, and the main candidate for embedding work, to avoid cloud costs.
  - 8 GB VRAM limits which model sizes and batch sizes fit.
  - A laptop can sleep, overheat and slow down, or leave the house.
- **Mini PCs:** two, CPU-only (Ryzen 7 6800H, 8 cores / 16 threads, 16 GB DDR5, Radeon 680M iGPU). They are the worker nodes of a Kubernetes cluster (one separate control plane) that runs Jellyfin, with iGPU passthrough for transcoding. The workers are virtual machines with less than the full machine: 6 CPUs, about 8 GB and no AVX (checked 2026-12-28), which slows CPU models and decoding. Candidates for decoding video, and the home of the query service ([ADR-002](arch/ADR-002-throughput-vs-latency.md)).
- **GPU laptop:** outside the cluster.
- **Storage:** media on TrueNAS, reached over NFS (see D6).

<!-- TODO: time budget, privacy (what may and may not leave the homelab), legal or ethical limits (e.g. no face recognition), own library only. -->

## D3. Goals and Non-Goals

**Order of work (decided 2026-12-28).** v1 is **quote search**: type a line, get the Moment it is said. Each later kind of search adds its own index over the same (media item, timestamp) results, so the subtitle index is not redone:

1. One hard-coded Moment shown in Jellyfin.
2. Quote search on a few titles.
3. Subtitle index for the whole library.
4. After v1: frame search for described scenes and objects (one pass over every video), then a reranker or an object detector only if results need it.

### Goals

When a user of the Jellyfin server searches for something like "red car" or "man and woman dancing", the goal is for Jellyfin to return the movies or TV shows most similar to that search, at the exact timestamp. For example, the "man and woman dancing" query should bring up scenes like Mia and Vincent dancing in Jack Rabbit Slim's or Mario and Gloria dancing in 8½, provided both movies are in the Jellyfin server's library. The media items that come up should be shown with the progress bar at the timestamp for the specific scene. This is similar to YouTube, where clicking a partially watched video, which shows a partial progress bar, starts playback at that timestamp.

<!-- TODO: turn the paragraph above into a short list of goals. -->

### Non-Goals

<!-- TODO: what you are explicitly NOT doing, e.g. fine-grained motion? named characters? other clients besides web? multi-language? -->

## D4. Success Metrics

Full definitions, and the reasons for them: [ADR-004](arch/ADR-004-evaluation-plan.md).

| Metric | Measured on | Target | Baseline |
|---|---|---|---|
| MRR@10 (decides every comparison and v1 success) | Single-answer queries, first 10 Moments in UI order | Beats best baseline (paired bootstrap, 95%) on dev; same direction on test. Numeric target set after baselines run | TBD |
| Recall@10 | Single-answer queries, first 10 Moments in UI order | Must not drop > 10 points vs. the default option; v1: no lower than the best baseline | TBD |
| Precision@10 (distinct hits) | Many-answer queries, judged pool, first 10 Moments before grouping | Must not drop > 10 points vs. the default option | TBD |
| Variety: different Media items with a correct Moment in the first 10 | Many-answer queries that span titles, before grouping | Mean must not drop by > 20% vs. the default option | TBD |
| Top-1, right Media item, start offset | Single-answer queries | Reported, not deciding | TBD |
| Per-category Recall@10 / P@10 | Each query category | Reported, directional; action/motion has no pass mark | TBD |
| Paraphrase score drop | One paraphrase per query | Reported, robustness only | TBD |

## D5. Evaluation Plan

**v1 uses the quote suite, with fixed pass marks** ([ADR-004](arch/ADR-004-evaluation-plan.md), What v1 uses; [evidence and sources](research/quote-eval-evidence.md)). It covers generated typing errors, real misquotes, quotes nobody says, a listening check, library access, watch progress and speed. The locked test has not run. The rest of this section, and the targets in D4, apply when frame search is added.

Decided in [ADR-004](arch/ADR-004-evaluation-plan.md). In short:

- **Hit:** a Moment inside a **Labelled span** or up to 3 s before it (single-answer); a yes under a frozen rubric (many-answer).
- **Queries:** 100 (70 single-answer, 30 many-answer), written and labelled by the user before seeing any output; five categories (object, action/motion, setting, dialogue, composite), English only.
- **Eval corpus:** about 20 media items with English text subtitles, chosen to include animation, dark, letterboxed, and motion-heavy content. Titles private.
- **Split:** 70 dev / 30 test by query, frozen before any system runs; test runs once.
- **Baselines:** subtitle BM25, subtitle dense, frames at 1 per second + SigLIP 2 B/16.
- **Candidates:** the best baseline, query routing (dialogue to subtitles, the rest to frames), late fusion + a reranker.
- **Comparing options:** the simpler option wins unless a paired bootstrap on dev shows a gain in MRR@10, with limits on how far Recall@10, Precision@10 and variety may drop. The reranker must also beat routing. MRR@10 gaps under about 0.10–0.15 can't be detected.
- **Judge:** a local VLM may extend many-answer pools only, if it agrees with the user at κ ≥ 0.8.

## D6. Data Sources and Scope

The media lives on a TrueNAS server on the LAN. Nginx Proxy Manager is set up on the NAS so that a hostname can be used to reach the server. The files themselves can be accessed through an NFS share. Processing media files on the TrueNAS server is not ideal; a more powerful device that supports GPU passthrough should do it. The server that is optimized for streaming media through Jellyfin can be used the same way, streaming keyframes to a device with a GPU for embedding. The mini PCs are another candidate for decoding and streaming frames (see D2).

### Library facts (census via the Jellyfin API, 2026-11-26)

The repo is public, so only coarse figures are recorded here. Exact counts live in `docs/private/library-facts.md`, which is gitignored and stays local.

- **Scale:** about 4,000 hours of video, mostly TV episodes, with movies making up roughly a third of the hours.
- **Subtitle coverage:** every movie and about 96% of episodes have English text subtitles. The rest (a few percent of episodes, concentrated in a handful of series) have only image-based subtitles, only other-language subtitles, or none.
- **Subtitle formats:** text subtitles are mostly SRT, with a substantial share of ASS. Almost every item with English text has it in an external sidecar file (corrected 2026-12-28; this line used to say most were embedded). Image-based subtitles (PGS/VobSub) are all embedded.
- **Labels are not proof** (checked 2026-12-28 across the library): about 1-2% of items labelled English have subtitles in another language, so the coverage above is an upper bound, and the indexer has to check the language itself.

**Consequences:**
- v1 needs no subtitle OCR or ASR. The eval corpus can be drawn entirely from media items that have English text subtitles.
- Almost every item with English text subtitles has a sidecar file (re-checked 2026-12-28), so indexing quotes reads small text files. Only a few dozen items need the video itself read.
- Subtitle parsing has to handle both SRT and ASS (ASS carries styling and positioning markup to strip), and both embedded streams and external sidecar files.
- Full-library indexing is on the order of 4,000 hours of video. That is the scale the throughput side of [ADR-002](arch/ADR-002-throughput-vs-latency.md) has to plan for post-v1.

## D7. System Overview

<!-- High-level flow and an architecture diagram. At v0, describe candidate shapes and point to the open decisions in D15. -->

Two workloads with different goals (see [ADR-002](arch/ADR-002-throughput-vs-latency.md)):
- **Offline indexing (throughput):** batch processing of the media library, on the GPU laptop, outside the cluster; started by hand and resumable.
- **Query serving (latency):** answering one user search. A query service (its own Deployment, CPU only) on the cluster's worker nodes embeds the query and searches the index; the Jellyfin plugin calls it by cluster DNS name ([ADR-003](arch/ADR-003-jellyfin-integration.md)).
- **Coupling:** both paths load the model pinned in one model manifest; the query service refuses an index stamped with a different model.

## D8. Data Model

<!-- Tables/entities, keys, and versioning (model and pipeline version on derived data). -->

## D9. Ingestion

<!-- Getting files to the workers: new, changed or deleted items, the queue, idempotency, recovery. -->

## D10. Extraction

<!-- Shots/segments, keyframes, subtitles, captions, embeddings. Known failure cases. -->

## D11. Retrieval and Ranking

<!-- Indexes, query flow, fusion, merging duplicate results, optional re-ranking or verification. -->

## D12. Agent and Tools

<!-- If it's built: what job the agent has that a pipeline can't do, its tools, its budgets, and how it's compared fairly against the pipeline. -->

## D13. Safety, Privacy, and Security

<!-- Per-user access control, API token scope, prompt injection, confirmation before actions, what data may leave the homelab. -->

## D14. Observability, Cost, and Latency

<!-- Tracing, GPU-seconds per video hour and per query, latency budget per stage, CI eval. -->

## D15. Open Decisions

<!-- One row per decision. Write the decision rule BEFORE running the experiment. Link the ADR once it exists. -->

| # | Decision | Options | Decided by (metric + rule) | Depends on | Decide by | Status | ADR |
|---|---|---|---|---|---|---|---|
| 1 | Integration approach | Plugin only; plugin + forked web client; sidecar + modified client; server fork | Meets D3 in the web client without writing watch state, access control inside Jellyfin, title search intact; lowest upgrade cost wins | Jellyfin integration research | | Accepted: plugin + forked web client | [ADR-003](arch/ADR-003-jellyfin-integration.md) |
| 2 | Overall retrieval approach (includes the Segment and the embedding model) | v1: word search (BM25) over subtitles. After v1: best baseline; query routing; late fusion + reranker, with SigLIP 2 B/16 at 1 frame per second as default | v1: scope decision. After v1: ADR-004's comparison rule | | | v1 direction set, ADR to write; frame search open | [ADR-001](arch/ADR-001-multimodal-rag-pipeline.md) |
| 3 | Separate the throughput path (offline indexing) from the latency path (per-query serving) | Query service on cluster CPU; on the GPU laptop; cluster with laptop fallback; sidecar in the Jellyfin pod | Query service p95 ≤ 500 ms on a worker node under transcoding load, v1 eval index; int8 only if recall holds | Overall retrieval approach | | Provisional: cluster CPU Deployment, laptop indexes | [ADR-002](arch/ADR-002-throughput-vs-latency.md) |
| 4 | Evaluation plan and success metrics | Span IoU; point ± N s; point in Labelled span; LLM judge only | Method decision; self-checked by the labelling trial | | | Accepted: point in Labelled span; MRR@10 decides; Recall@10, P@10 and variety are guardrails | [ADR-004](arch/ADR-004-evaluation-plan.md) |
| 5 | Which frames scene search indexes (after v1) | One per 2 s; with extra frames for skipped shots; scene cuts; keyframes; keyframes with gaps filled | No worse than one per 2 s (95% range above -0.02 MRR@10 and -2 points in the top 10), and faster in the same software | Embedding model | | One per 2 s, plus one per skipped shot | [ADR-005](arch/ADR-005-frame-sampling.md) |

## D16. Risks and Milestones

### Risks

| Risk | Impact | Mitigation / planned experiment |
|---|---|---|
| Capturing movement while indexing frame by frame will be a challenge. | | |
| Only one GPU, and it's a laptop (8 GB VRAM): limits model size and indexing throughput, and the laptop may not always be available. | | |

### Milestones

| Week | Milestone | Done when |
|---|---|---|
| | | |

---

## Changelog

| Date | Stage | Change |
|---|---|---|
| 2026-11-23 | v0 | Restructured into D1–D16; brainstorm moved to notes.md; hardware constraints added; ADR-001 and ADR-002 opened. |
| 2026-12-14 | v0 | ADR-002 Provisional: query service on the cluster CPU, indexing on the laptop, model pinned by a manifest; mini PC and cluster facts in D2. |
| 2026-12-14 | v0 | ADR-004 Accepted: evaluation plan; D4 and D5 filled in. |
| 2026-12-23 | v0 | ADR-004 amended: MRR@10 decides ranking changes and v1 success; variety measured on many-answer queries. |
| 2026-12-24 | v0 | ADR-004 amended again: MRR@10 decides every comparison, Precision@10 scored before grouping, variety only on queries that span titles, query routing added as a candidate; Segment and embedding model folded into the retrieval decision (D15 row 2). |
| 2026-12-28 | v0 | v1 narrowed to quote search over subtitles; frame search, reranking and the full eval move after v1 (D3, D5, D15 row 2, ADR-004). |
| 2026-12-28 | v0 | Evidence added: [frame sampling and model size](research/frame-sampling-evidence.md), [indexing speed limits](research/indexing-speed-limits.md), [scene search prototype](research/scene-search-prototype.md) with query routing. The prototype indexes 1 frame per 2 s plus one per otherwise skipped picture; ADR-004's baseline still says 1 per second and has to be reconciled before the eval. |
| 2026-12-28 | v0 | v1 gets its own quote eval suite with fixed pass marks (D5, ADR-004). Subtitle facts corrected in D6: almost all are sidecar files, and about 1-2% of files labelled English are not. [Indexing speed](research/indexing-speed-limits.md) rewritten: keyframes only runs about 10 times faster but fails the quality test. ADR-005 opened, keyframes with gaps over 2 s filled was chosen, then not confirmed on real pictures; decided: one per 2 s plus one per skipped shot. |
| 2026-12-29 | v0 | Quote results under a score of 0.75 are labelled "No exact match. Closest lines:" instead of being hidden or shown as found. Measured on 186 fresh quotes of 5-14 words: no exact quote is labelled, 93% of quotes with one wrong word are found without the label, and 14% (10-20%) of quotes nobody says still pass for found. |
| 2026-12-30 | v0 | v1 quote eval tightened before its locked test (D5, ADR-004): larger samples, real misquotes from public posts, marks for contractions, typed titles and quotes nobody says, a listening check, SRT only, and a limit on retries. [Evidence](research/quote-eval-evidence.md). |
