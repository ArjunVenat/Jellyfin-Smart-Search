# How fast can indexing go on this hardware?

Measured 2026-12-28 on the indexing laptop (RTX 4060 Laptop, i7-13700H with Iris Xe graphics, Wi-Fi to the NAS).

**Question.** Can indexing be made 100 times faster than the first overnight run?

**Answer.** No, not on this hardware with this model and sampling. The run did 43x realtime, so 100 times faster is about
4,300x. The model alone, given free video, stops at about 830x. 100x *realtime* is within reach only by not reading
whole files.

## Each stage on its own
| Stage | Fastest measured | Against the 43x run |
|---|---|---|
| NVIDIA decoder, every frame, local 1080p files | 47-49x, the same with 1, 3 or 5 files at once | 1.1 times |
| Reading whole files from the NAS | 37-38 MB/s from its memory = about 95x; 21-26 MB/s for fresh data = about 55-65x | 2.2 / 1.3-1.5 times |
| Intel graphics decoder, every frame | 82x | 1.9 times |
| CPU decoder, every frame | 95x | 2.2 times |
| All three decoders added together (not run together) | 224x at most | 5.2 times |
| Keyframes only, read from the NAS | 146x with 4 files at once (59x with 12) | 3.4 times |
| Model in PyTorch, 1 frame per 2 s | 412 images/s = about 825x | 19 times |
| Keyframes only, local files | 1,026x (CPU), 1,350x (NVIDIA) | 24-31 times |

## Why 100 times is impossible here
1. **Model (as run in PyTorch).** 4,300x realtime at 1 frame per 2 s needs 2,150 images per second. PyTorch on this GPU does 412, and larger batches do
   not help. Even with instant reading and decoding, the gain stops at 19 times, or 13 times with the extra frames for
   quick cuts.
2. **Network.** Whole files average 1.41 GB per hour of video, so 4,300x needs about 1,700 MB/s. The Wi-Fi carries about 37,
   and a gigabit cable about 110.
3. **Decoding.** Every frame, on every decoder in the laptop, adds up to about 224x.

The network and decoding each rule it out alone. The model figure is a limit of the current software, not proof of the GPU's
limit: vLLM and other engines were not tested. Sampling 1 frame per 10 s would still need about 430 images per second, and it found fewer
moments in the [sampling test](frame-sampling-evidence.md).

## What limited the overnight run
Mainly the NVIDIA decoder: the run was at about 90% of its local-disk limit. Fresh reads from the NAS come next, so using
the other decoders should give about 55-65x before the NAS or Wi-Fi limits it. That is an estimate, not a test.

## Adding the Intel graphics
Two films on the NVIDIA decoder plus two on the Intel graphics ran at **51-70x (average 58x)** over two minutes, against
41-43x before. **That did not last: over half an hour it averaged about 39x, so there was no real gain.** A game was open at
the time, so it should be repeated on an idle laptop. NAS reads were 17-23 MB/s.

- Same frames at the same times. Model similarity to the NVIDIA version: median 0.992 on two films (5th percentile 0.977),
  0.996 on three clips. Neighbouring frames of one shot score 0.964. Its effect on search ranking was not tested.
- FFmpeg's `fps` filter is slow on Intel frames (17x against 43x), so it runs after the frames are copied out.

## Would the mini PCs help?
Tested with a temporary pod on the worker without Jellyfin (4 CPUs, read-only media) while the overnight run continued.

| Test | Result |
|---|---|
| Decode every frame, 4 CPUs | 32x |
| Read from the NAS, data already in its memory | 78 MB/s |
| Read from the NAS, fresh data | 0-10 MB/s |

They can decode, and their network link is fine, but fresh data from the NAS's hard disks is too slow to feed them. With the
run's own reads (about 17 MB/s), the disks delivered roughly 25 MB/s in total, or about 60x. **More decoders cannot pass that
until the disks deliver more.** The workers are virtual machines with 6 CPUs, 8 GB and no AVX, which also slows decoding.

## Limits of these tests
- Short runs: 1 to 18 s, on four H.264 samples or a few NAS files, with other apps open. HEVC and 4K were not tested.
- NAS speed varied a lot between runs.
- Keyframes gave about 600 frames per hour of video, against 1,800 or more now. **Their search quality is untested**, and
  they would miss many brief shots.

Code: `tools/probe/dec.py`, `lim2.py`, `nettest.py`, `nettest2.py` (probe branch).
