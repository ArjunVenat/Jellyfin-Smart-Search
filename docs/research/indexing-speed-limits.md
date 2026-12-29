# How fast can picture indexing go on this hardware?

Measured 2026-12-28 on the indexing laptop (RTX 4060 Laptop, i7-13700H, Wi-Fi to the NAS). Media is on one spinning disk in the NAS.

**Question.** Can indexing be made 100 times faster than the first overnight run? That run did 43x realtime (43 hours of video per
hour), so the target is about 4,300x.

**Answer so far.** About 10 times: **450x realtime, sustained over 66 minutes and 237 films**, by reading only keyframes. The disk is now
the limit. **But keyframes alone find fewer scenes** (below), so this is not a free gain. 100 times looks out of reach from this disk, but not every option has been tried.

> **This page replaces an earlier version that said 100 times was impossible.** That version assumed every frame had to be read and decoded, and
> took the speed of PyTorch as the limit of the GPU. Both assumptions were wrong.

## What changed
A video file stores a complete picture (keyframe) every few seconds, and an index of where they are. The first run read and decoded whole files. The new
one reads that index, fetches each keyframe with a single read, decodes it by itself and embeds it with TensorRT.

## Each stage

| Stage | First run's method | Best measured |
|---|---|---|
| Decoding, local 1080p clips | 47-52x (NVIDIA, every frame) | 2,547x NVIDIA, 2,306x CPU, 3,612x together (keyframes) |
| SigLIP 2 B/16, 256 px | 412-455 images/s (PyTorch) | 647 images/s (TensorRT, half precision, same vectors) |
| SigLIP 2 B/32 | not tried | 2,770 images/s (TensorRT) |
| Reading from the NAS | 137-155x (whole files) | 582-1,214x (keyframes, 8-second tests) |
| **Whole chain** | **43x** | **450x over 66 minutes** |

The whole chain ran at 531x after 10 minutes, 486x after 24 and 450x after 66. The cause of the decline is not known.

## Search quality
**Keyframes alone fail.** 2,569 searches made from saved scene descriptions with known times (4 titles, searched among 22). The pass mark was set first:
the whole 95% range must stay above -0.02 MRR and -2 points in the top 10.

| Pictures | Per hour | Top 10 | MRR | MRR change (95% range) | Top-10 change, points | Verdict |
|---|---|---|---|---|---|---|
| 1 per 2 s | 1,800 | 65.9% | 0.407 | reference | reference | |
| Keyframes | 708 | 53.4% | 0.330 | -0.076 (-0.091 to -0.061) | -12.4 (-14.4 to -10.5) | fail |
| Keyframes, gaps over 4 s filled | 1,247 | 62.1% | 0.386 | -0.021 (-0.031 to -0.010) | -3.7 (-5.1 to -2.4) | fail |
| Keyframes, gaps over 2 s filled | 2,174 | 65.3% | 0.407 | 0.000 (-0.007 to +0.008) | -0.6 (-1.6 to +0.5) | pass |
| 1 per 5 s | 720 | 58.3% | 0.355 | -0.051 (-0.064 to -0.039) | -7.6 (-9.3 to -5.9) | fail |

The descriptions were written by a local AI from whole-second frames, which favours regular sampling somewhat. Keyframes were stood in for by the nearest
whole-second frame. Filling gaps needs the frames between keyframes decoded, so its speed will be much lower; it has not been measured.

An earlier, smaller test could not show this loss: 34 judged visual queries, 22 titles. One set of queries and mostly one AI judge, so treat it as a rough check.

| Pictures | Per hour | Right first | Top 10 | MRR | MRR change (95% range) |
|---|---|---|---|---|---|
| B/16, 1 per 2 s | 1,800 | 15 | 27 | 0.564 | reference |
| B/16, keyframes | 708 | 14 | 27 | 0.531 | -0.033 (-0.132 to +0.063) |
| B/32, 1 per 2 s | 1,800 | 12 | 26 | 0.497 | -0.067 (-0.178 to +0.045) |
| B/32, keyframes | 708 | 13 | 24 | 0.499 | -0.065 (-0.209 to +0.072) |

- **Shots with no picture at all** (13,221 shots): keyframes 17.3%, 1 per 2 s 11.7%, keyframes with gaps over 2 s filled 6.9%.
- Some B/32 and keyframe results had no verdict and count as wrong, which works against those rows.

## What limits it now
Every keyframe costs the disk one jump. It served 167 a second in the best short test and about 93 over the long run. 4,300x at one keyframe per
4-5 s needs roughly 900. Staying within 167 would mean one picture per 26 s.

## What did not help
- **Intel graphics:** 58x with NVIDIA for two minutes, about 39x over half an hour (a game was open); 85x on keyframes.
- **Mini PCs:** 32x with 4 CPUs, but fresh NAS reads of 0-10 MB/s beside the run.
- **More readers:** 520x with 8, 405x with 16, 365x with 32. One film each, so only a rough comparison.

## Not tried
- **vLLM.** The chain needs about 93 images/s and TensorRT does 647, so no gain is expected while the disk is the limit.
- **Fewer pictures per film** on purpose, and media on an SSD.

## Limits of these tests
- Stage tests lasted seconds, on four H.264 clips or a few NAS files. NAS speed varied a lot between runs.
- mp4 indexes hold decoding times. Using them directly put pictures up to 0.17 s off; this was found and corrected by comparing with the first index.

Code: `tools/probe/fastindex.py` (probe branch); first version: `dec.py`, `lim2.py`, `nettest.py`, `nettest2.py`.
