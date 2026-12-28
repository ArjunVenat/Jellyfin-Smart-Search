# Scene search prototype

Built 2026-12-28 on the indexing laptop. A prototype outside Jellyfin, for trying searches; not production code.

## How it works
1. **Index.** One frame per 2 seconds, plus one frame from each picture that would otherwise be skipped. SigLIP 2 B/16 turns
   each frame into 768 numbers. Frames, vectors and one English subtitle file are saved per film.
2. **Route.** A search that closely matches a subtitle line goes to the quote index. Everything else goes to the pictures.
   People can also choose Scenes or Quotes themselves.
3. **Titles.** A film title inside the search is recognised, removed from the description, and that film is shown first.
4. **Search.** Pictures: the description is compared with every frame on the CPU. Quotes: word search with typo tolerance.

Size now: about 240 films, 1.2 million frames, 340,000 subtitle lines. A picture search usually takes 0.15-0.3 s and a quote
search 0.03-0.05 s on the laptop. Neither has been timed on the cluster.

## Why routing, and no reranker yet
From the earlier experiment: 40 searches over 22 titles.

| Approach | Right first | In the top 10 | MRR |
|---|---|---|---|
| Pictures only | 16 | 28 | 0.49 |
| BM25 and pictures merged (RRF) | 11 | 34 | 0.48 |
| **Routing** | 21 | 34 | 0.63 |
| Merged, then reranked | 25 | 35 | 0.71 |

The reranker's lead over routing is too small to prove with 40 searches, and it needs a GPU for every search. The rule in
[ADR-004](../arch/ADR-004-evaluation-plan.md) stands: it must clearly beat routing.

## Routing check
On examples not used to set the rule: 59 of 60 exact lines and 23 of 24 scene phrases were sent the right way, but only
34 of 60 lines with a wrong word. The right moment came first for 56 of the exact lines and 31 of the damaged ones.

## Known weaknesses
- Some results match only part of a description. The closest pictures are always shown, even when nothing fits.
- Character and actor names are not recognised.
- Misremembered quotes are often treated as scenes.
- The extra frames for quick cuts have not been shown to help yet.
