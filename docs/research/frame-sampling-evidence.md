# Which frames to index, and with which model

Measured 2026-12-28. Status: **sampling superseded by [ADR-005](../arch/ADR-005-frame-sampling.md); model choice open** (larger model being re-tested on 22 titles).

**Question.** Is one frame per second with the smallest model the best trade between indexing time and quality?

**Answer.** No. One frame every 2 seconds scored the same on ordinary descriptions, with half the vectors, but it skips
more brief shots (see below), which the descriptions did not test. Scene cuts are worse. A larger model found
more in a small test, so "the smallest model is enough" is not proven.

> **Later the same day:** a test with 2,569 searches showed that 1 per 5 s and keyframes only both lose quality, which the 34 searches
> below were too few to show. See ADR-005, experiment 3.

## Method
- 40 descriptions written from memory. The 34 visual ones are scored here; the 6 quotes belong to subtitle search.
- Frames only: no subtitles and no reranker. A result counts if the described moment is in the clip (2 s before to 6 s after).
- All sampling rules reuse the same stored 1 fps vectors, so only the choice of frames differs. "Every N seconds" is
  averaged over every possible starting second.
- Claude judged the clips from contact sheets that did not show which method found them: about 830 new verdicts.
- 95% ranges come from resampling the queries 10,000 times. A range that includes 0 means no difference was shown.
- MRR is the average of 1/rank of the first correct result: 1.0 means always first.

## Sampling: 22 titles, 34 hours, small model (SigLIP 2 B/16)
| Frames indexed | Vectors per hour | First | Top 10 | MRR | MRR change vs 1 per s (95% range) | Top-10 change (95% range) |
|---|---|---|---|---|---|---|
| 1 per second | 3,600 | 16.0 | 28.0 | 0.574 | reference | reference |
| **1 per 2 s** | 1,800 | 16.5 | 27.5 | 0.588 | +0.013 (-0.015 to +0.043) | -0.5 (-1.5 to 0) |
| 1 per 3 s | 1,200 | 17.3 | 27.0 | 0.601 | +0.027 (-0.023 to +0.077) | -1.0 (-2.7 to +0.7) |
| 1 per 5 s | 720 | 16.6 | 26.2 | 0.583 | +0.009 (-0.045 to +0.065) | **-1.8 (-3.8 to -0.2)** |
| 1 per 10 s | 360 | 14.9 | 24.7 | 0.541 | -0.033 (-0.097 to +0.031) | **-3.3 (-5.7 to -1.1)** |
| First frame after each scene cut | 373 | 8.0 | 22.0 | 0.374 | **-0.200 (-0.332 to -0.077)** | **-6.0 (-11.0 to -1.0)** |
| Middle frame of each 3-12 s shot segment | 444 | 14.0 | 26.0 | 0.549 | -0.026 (-0.135 to +0.087) | -2.0 (-5.0 to 0) |

Scores are out of 34. Bold changes are ones the test can tell apart from zero. The 5 s and 10 s rows still have 8 and 26
unjudged clips on average, so their scores could rise a little.

## Brief shots: what sparser sampling skips
Counted from detected scene cuts: 13,221 shots, median 3.6 s, 27% of them under 2 s.

| Frames indexed | Shots with no frame at all | Share of running time |
|---|---|---|
| 2 per second | 2.2% | 0.04% |
| 1 per second | 4.7% | 0.2% |
| 1 per 2 s | 11.6% | 1.0% |
| 1 per 3 s | 19.5% | 2.5% |
| 1 per 5 s | 33.1% | 6.2% |

- For shots that 1 per second catches and 1 per 2 s skips, the closest frame kept within 5 s had a median similarity of
  0.916. Neighbouring frames of one shot score 0.964 and random frames of a title 0.719. So a related picture is
  usually kept, but only 25% of the time is it as close as a typical neighbouring frame.
- One of the 34 descriptions, an action, was found at rank 2 or not at all depending on the starting second.
- **Not tested:** searches written for brief moments, and things that flash up inside a shot without a cut. The cut
  detector also misses some cuts, so the real number of skipped shots is higher.
- **Candidate:** 1 per 2 s plus one frame from every shot that would get none. Counted from the
  cut list above it adds 2-3%, but the more sensitive detector now in use added 6%, 44% and 52% on the first three
  movies. Its effect on search quality is not tested yet.

## Models: 4 titles, 6 hours, 1 frame per second
| Model | GPU minutes per hour of video | First | Top 10 | MRR | MRR change vs small (95% range) |
|---|---|---|---|---|---|
| SigLIP 2 B/16 (small) | ~1 | 21 | 29 | 0.684 | reference |
| **SigLIP 2 So400m (larger)** | ~2.7 | **26** | 30 | **0.798** | **+0.114 (+0.026 to +0.216)** |
| PE-Core L | ~2.2 | 23 | 32 | 0.767 | +0.082 (-0.025 to +0.190) |
| Qwen3-VL-Embedding 2B, 4 frames per segment | ~2.4 | 20 | 31 | 0.672 | -0.012 (-0.173 to +0.150) |
| Captions by Qwen3-VL 4B, searched by meaning | ~26 | 15 | 25 | 0.532 | -0.152 (-0.322 to +0.017) |

So400m at 1 per 2 s: 23 first, 30 in the top 10, MRR +0.062 (-0.026 to +0.162). It also takes about 260 ms to read a
query on a laptop CPU, against 60 ms for B/16.

**Correction.** Earlier notes said larger models gave no gain. Part of that evidence came from a local AI judge later
found unreliable. Several models were compared at once, so So400m's lead could still be partly luck.

## Indexing speed (RTX 4060 laptop, video read from the NAS over Wi-Fi)
| Setup | Speed |
|---|---|
| As first built (resize and scene detection on the CPU) | 9-28x realtime, reading only |
| Resize on the GPU, 1 per second, including the small model | 39x |
| Resize on the GPU, 1 per 2 s, including the small model | 50x |
| Same decoding from a local disk, no model | 108x for a 720p file; 47-49x for 1080p films |

Fewer frames save little reading time, because the whole video is fetched and decoded either way. The NVIDIA decoder is
the main limit (see [indexing speed limits](indexing-speed-limits.md)). Vectors made with GPU resizing match the tested ones (median cosine 0.997).

## Limits
- 34 queries is a small test: it can miss small differences.
- One person's library, agent-written queries, and one AI judge.
- Speed runs lasted a minute or less each; a night-long run may slow down from heat.
- Not tested: more than 1 frame per second, or keyframes only (decoded at 47-118x in a short test).

Code: `tools/probe/sampling.py`, `judge_sheets.py`, `sampling_stats.py`, `brief.py`, `bench_decode.sh`, `bench_pipeline.py` (probe branch).
