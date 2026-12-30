# ADR-005: Which Frames Scene Search Indexes

- **Status:** Decided. Option B, after the confirming test (Experiment 5) did not confirm option F.
- **Tracking issue:** none yet
- **Date opened:** 2026-12-28
- **Date decided:** 2026-12-28 (direction)
- **D15 row:** 5

**In one sentence:** index one frame every 2 seconds, plus one for every shot that would otherwise have none.

## Context

Scene search compares a description with stored pictures of the video, so a moment with no stored picture cannot be found directly. More pictures find more, but
cost reading, decoding, model time and storage. The library is about 4,000 hours, on one spinning disk, indexed by one laptop (D2). This is for the step after
v1; v1 searches quotes and needs no frames.

A **keyframe** is a picture stored complete in the video file. The frames between keyframes store mostly what changed, so reaching one means decoding forward from the
keyframe before it. The encoder decides where keyframes go: usually at a scene cut, and after a maximum interval. In 22 test titles they came once per 3 to
10 seconds on average, and never more than about 10 seconds apart.

## How we got here

| Step | What we believed | What we found | What it changed |
|---|---|---|---|
| 1 | One frame per second is the safe choice | One per 2 s scored the same on 34 searches | Halved the pictures |
| 2 | One picture per scene cut might be enough | Clearly worse: 8 right first of 34, against 16 | Ruled out cuts alone |
| 3 | One per 2 s misses little | It gives no picture to 12% of shots (raised by the user) | Added one picture per skipped shot |
| 4 | Indexing cannot go much faster than 43x realtime | The user refused the argument and asked for trials. Reading only keyframes ran at about 460x | Keyframes became the leading option |
| 5 | Keyframes find about as much: 14 against 15 right first of 34 | The user asked for proof. On 2,569 searches they lost 12 points in the top 10 | **Ruled out keyframes alone** |
| 6 | The loss comes from long gaps between keyframes | Filling gaps over 2 s removed it; filling only gaps over 4 s did not | Gap filling was chosen |
| 7 | Gap filling is as good as one per 2 s, and faster | On the real pictures it missed the quality mark narrowly, and was only 5% faster | Went back to one per 2 s plus skipped shots (option B) |

Steps 1 and 5 share a lesson: 34 searches were too few to show a loss of this size.

## Options Considered

| Option | Pros | Cons | Pictures per hour |
|---|---|---|---|
| A. One per 2 s | Simple; the quality reference | Ignores cuts: 12% of shots get no picture. Whole video must be decoded | 1,800 |
| B. One per 2 s, plus one per skipped shot (first full run) | Covers brief shots | Every frame must be decoded to find the shots; 43x realtime | about 2,400 |
| C. First frame after each cut | Few pictures | Clearly worse | 373 |
| D. Keyframes only | About 460x realtime | Fails the quality test | 708 |
| E. Keyframes, gaps over 4 s filled | Fewer pictures than A | Fails the quality test | 1,247 |
| **F. Keyframes, gaps over 2 s filled** | Matches A's quality; fewest shots without a picture | 20% more pictures than A; about 69% of the video must still be decoded | 2,174 |

## Decision Rule

Written before experiment 3 ran:

1. **Quality:** against one per 2 s, the whole 95% range of the change must stay above **-0.02 MRR@10** and above **-2 points** in the top 10.

Written before experiment 5 ran:

2. **Speed:** in the same software, on the same files, it must take less total time than one per 2 s. If it does not, the simpler one per 2 s wins, unless
   the user prefers fewer missed shots.
3. Rule 1 must also hold on the pictures the tool really produces.

## Experiment and Evidence

> **These scores compare options; they do not say how good scene search is.** Only the one scene a description was written from counts as right, even if another
> moment shows the same thing. Real use is judged by whether the moment shows what was asked for ([ADR-004](ADR-004-evaluation-plan.md)).

**1. Small judged test.** 34 visual searches, 22 titles, 34 hours, SigLIP 2 B/16. Good enough to rule out C, too small for the rest.
[Details](../research/frame-sampling-evidence.md)

**2. Shots with no picture.** 13,221 detected shots, 27% of them under 2 s:

| Option | All shots | Under 1 s | 1-2 s | 2-5 s | Over 5 s |
|---|---|---|---|---|---|
| A. One per 2 s | 11.7% | 73% | 25% | 0% | 0% |
| D. Keyframes | 17.3% | 59% | 23% | 16% | 5% |
| E. Gaps over 4 s filled | 11.3% | 58% | 20% | 6% | 0% |
| **F. Gaps over 2 s filled** | **6.9%** | 54% | 9% | 0% | 0% |

Keyframes help with brief shots because encoders tend to put one on a cut. They miss longer shots where the encoder saw no need for one.

**3. Large quality test.** 2,569 searches from saved scene descriptions with known times (4 titles), searched among all 22. Nobody judges the results.

| Option | Right first | Top 10 | MRR@10 | MRR change (95%) | Top-10 change, points (95%) | Rule 1 |
|---|---|---|---|---|---|---|
| A. One per 2 s | 29.3% | 65.9% | 0.407 | reference | reference | |
| D. Keyframes | 23.6% | 53.4% | 0.330 | -0.076 (-0.091 to -0.061) | -12.4 (-14.4 to -10.5) | fail |
| E. Gaps over 4 s filled | 27.7% | 62.1% | 0.386 | -0.021 (-0.031 to -0.010) | -3.7 (-5.1 to -2.4) | fail |
| **F. Gaps over 2 s filled** | 29.8% | 65.3% | 0.407 | 0.000 (-0.007 to +0.008) | -0.6 (-1.6 to +0.5) | **pass** |
| One per 5 s | 25.5% | 58.3% | 0.355 | -0.051 (-0.064 to -0.039) | -7.6 (-9.3 to -5.9) | fail |

One per 5 s uses as many pictures as keyframes and loses less, so keyframes are not special in themselves. **What matters is the longest gap.** The title with a
keyframe every 10 s fell from 70% to 50% in the top 10; the one with a keyframe every 3 s fell from 52% to 48%.

**4. First speed trial.** Four 6-minute local clips, CPU decoding, another job running: F 160x realtime, A 138x, A decoding every frame 97x. Far too small to decide.

**5. Real pictures.** Experiment 3 repeated on the pictures the tool really produced, all 22 titles:

| Option | Right first | Top 10 | MRR@10 | MRR change (95%) | Top-10 change, points (95%) | Rule 1 | Shots with no picture |
|---|---|---|---|---|---|---|---|
| A. One per 2 s | 27.4% | 63.9% | 0.384 | reference | reference | | 11.8% |
| **F. Gaps over 2 s filled** | 28.2% | 62.5% | 0.391 | +0.007 (-0.005 to +0.020) | -1.4 (-2.9 to 0.0) | **fail** (top 10) | 7.0% |
| B. A, plus one per skipped shot (extras are stand-ins) | 27.6% | 64.4% | 0.387 | +0.004 (0.000 to +0.007) | +0.5 (0.0 to +0.9) | pass | 0.8% |

F is not shown to be worse, but it is not shown to be good enough either. Moving option A by one second changes its top 10 by 1.6 points, so the test is close to its limit.

Speed, five films (10.9 hours), balanced order: F 88x realtime, A 84x. One run each, so no real difference is shown. A first race over all 22 titles was thrown out: the tool jumped to
the wrong keyframe in 5 files and repeated pictures. It is fixed, and the tool now refuses a film with such gaps.

## Decision

**Option B**, chosen by the user on 2026-12-28. The user had first chosen option F, after experiment 3. Experiment 5 then failed rule 3, so by the rule written beforehand one per 2 s
wins, unless the user prefers fewer missed shots.

The user does, and option B does better than F on both counts. Its cost is speed: every frame is decoded to find the shots. It ran at 43x in the older tool and is not measured in the new one.

The 10 times faster figure belongs to keyframes alone, which failed.

## Consequences


- About 2,400 pictures per hour of video, unevenly spaced. Every picture must be stored with its own time; nothing may assume a fixed rate.
- Every frame has to be decoded to find the shots, so indexing stays near 43x realtime until a faster version is built.
- Any keyframe-only index is a stand-in, and must be marked as such in its own description file (`"sampling": "keyframes"`).
- [ADR-004](ADR-004-evaluation-plan.md) still names one frame per second as its default. That has to be settled before the scene-search eval runs.

## Known Limitations / What Would Change This

- **The descriptions in experiment 3** were written by a local AI from evenly spaced whole-second frames of 4 titles. That slightly favours option A, and they are longer
  and more literal than what people type.
- **Experiment 3 used stand-ins:** the nearest whole-second picture, not the real keyframe. Experiment 5 repeated it with real ones.
- **Brief moments:** no test yet uses searches written for things on screen under 2 s. Experiment 2 only counts pictures.
- **One picture model** (SigLIP 2 B/16). A different model may need different spacing.
- **The extra frames in experiment 5 were stand-ins,** from that test's own list of cuts (46 an hour). The tool's own detector adds about 590 an hour.
- **What would overturn it:** a method that passes rule 1 on real pictures, leaves as few shots without one, and is much faster.

Code (probe branch): `gapindex.py`, `keyframe_quality.py`, `keyframe_shots.py`, `sampling.py`. Speed background: [indexing speed](../research/indexing-speed-limits.md).
