# ADR-002: Separate Throughput (Offline Indexing) from Latency (Query Serving)

- **Status:** Provisional
- **Tracking issue:** [Separate indexing from serving (ADR-002)](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/11)
- **Date opened:** 2026-11-23
- **Date decided:** 2026-12-14
- **D15 row:** 3

## Context

The system has two workloads with different goals:

- **Throughput path: offline batch indexing of the media library.** Decode video, detect shots, extract frames and subtitles, embed, store. Measured in video hours per day and GPU-seconds per video hour. Latency per item barely matters; total completion time and cost do.
- **Latency path: one user query.** Embed the query, search, return. Measured in p50/p95 milliseconds. Volume is tiny, but every query is waited on.

*Designing Data-Intensive Applications*, *AI Engineering* and *Inference Engineering* all argue for optimizing these two separately: batch systems trade latency for throughput (large batches, queues, retries), while serving systems do the opposite.

Hardware (D2): one RTX 4060 Laptop GPU (8 GB VRAM), which can sleep or leave the house, and a Kubernetes cluster whose two worker nodes are CPU-only mini PCs (Ryzen 7 6800H, 8 cores, 16 GB) that also run Jellyfin and its transcoding.

[ADR-003](ADR-003-jellyfin-integration.md) already fixes the shape of the query path: the Jellyfin plugin calls a separate **query service** with a shared secret, and returns "unavailable" if it does not answer within about 2 s. The query service knows nothing about Jellyfin users. This ADR decides where that service runs, how it stays clear of indexing, and how the two paths stay on the same model.

Inputs: [prior-art research](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/4) (one model on both paths; refuse on version mismatch; embeddings keyed by model version, cut over after backfill) and [model research](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/5) (query text encoding on CPU estimated fast enough, not measured).

## Options Considered

| Option | Pros | Cons | Cost (time / GPU / complexity) |
|---|---|---|---|
| A. Query service on the cluster (CPU), indexing on the laptop GPU | No GPU contention; search works while the laptop is asleep or away; always-on hardware | CPU text encoding is slower than GPU (unmeasured); shares nodes with Jellyfin transcoding | Low |
| B. Query service on the GPU laptop | Fastest encoding | Search goes down whenever the laptop sleeps or leaves; queries queue behind batch jobs, so priority or pausing is needed | Medium |
| C. Cluster by default, laptop GPU when awake (Immich-style fallback) | Fast when the laptop is up | Two code paths that must produce identical vectors; more moving parts for little gain if A is fast enough | Medium–high |
| A1. (A) as a sidecar container in the Jellyfin pod | Same node, localhost call | Every query-service change (a new model, limits, image) recreates the pod and restarts Jellyfin, cutting off streams | Low |

## Decision Rule

Written before measuring.

1. **Latency:** on a cluster worker node, warm, against the v1 eval corpus index, while Jellyfin is transcoding a stream on the same node, the query service answers with **p95 ≤ 500 ms**. Text-encoder time is recorded but does not decide pass or fail. The 500 ms is this service's share of a **1 s end-to-end target** (from the request leaving the browser to results drawn, per Nielsen's response-time limits); the full budget is D14's.
2. **Precision:** the query artifact starts as fp32 ONNX. An int8 export replaces it only if eval recall shows no measurable loss against fp32.
3. Tie-breaker: the simpler setup (fewer runtimes, fewer code paths) wins within noise.

If (1) fails: try int8 (subject to 2), then a smaller text tower; option C is the last resort.

## Experiment and Evidence

Not yet run. The confirming experiment is the measurement in Decision Rule (1) and (2). It needs the embedding model chosen ([Embedding model choice](https://github.com/ArjunVenat/Jellyfin-Smart-Search/issues/9)) and a v1 eval corpus index to exist.

## Decision

**Option A, deployed as its own Deployment (not a sidecar).** Provisional until the experiment above is run.

- **Query serving:** a separate Kubernetes Deployment with a ClusterIP Service on the worker nodes, CPU only. It embeds the query text and searches the index. The plugin reaches it by cluster DNS name (e.g. `smart-search-query.<namespace>.svc.cluster.local`), set with the shared secret in the plugin's settings, never by IP. CPU and memory requests and limits keep it from starving Jellyfin or transcoding on a 16 GB node.
- **Indexing:** runs on the GPU laptop, outside the cluster, started by hand and resumable. Queries never touch the laptop, so there is no GPU contention and no scheduling between the paths. When the laptop is away, search keeps working; only new Media items wait to be indexed.
- **Model coupling:** one **model manifest** in the repo pins the checkpoint id, the text-encoder artifact hash, and the image-tower precision. The indexer and the query service both load their model from it.
  - Every stored vector is stamped with checkpoint + text-encoder artifact. The query service refuses to search an index whose stamp differs from its own, and the plugin shows "unavailable": wrong-model vectors give meaningless rankings, silently.
  - Subtitles and queries are embedded with the **same text-encoder artifact**, so the two are produced identically. Frames use the image tower from the same checkpoint on the GPU; only the checkpoint has to match across towers.
  - Changing the checkpoint is a **breaking change for the whole index**: re-embed everything under the new stamp alongside the old one, then redeploy the query service with the new manifest. The refusal is the safety net if the order is wrong.

## Consequences

- No priority, pausing, or GPU scheduling machinery is needed in v1.
- Search availability depends on the cluster only; indexing lag depends on the laptop being home and awake (D9).
- The index store must be reachable from both the laptop (writer, outside the cluster) and the query service (reader, inside it). Its form is D8's and D9's.
- The query service is a second always-on workload on the worker nodes and competes with transcoding for CPU; the latency rule measures exactly that case.
- Upgrading the embedding model is a planned migration, never a redeploy alone.

## Known Limitations / What Would Change This

- **Unmeasured:** query latency on the 6800H. Estimated at tens of milliseconds for a text tower the size of SigLIP 2's, but this is an estimate. If p95 > 500 ms under transcoding load after int8 and a smaller text tower, revisit option C.
- **Unmeasured:** int8's cost to recall. If it drops measurably, stay on fp32 ONNX.
- If the index grows (full-library indexing, post-v1) until brute-force or in-memory search no longer fits the 500 ms or the node's memory, the search half of the query service needs revisiting (D11), not this split.
- Immich's fallback to a second ML server was not verified for text queries; it only matters if option C is ever needed.
