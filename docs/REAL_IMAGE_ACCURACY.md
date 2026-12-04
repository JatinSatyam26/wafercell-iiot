# Tape check on real wafer images (bench 3, 2026-12-03)

Two checks look at every wafer under the inspection camera:

- **The cell's HSV colour check** (`vision_core.py`, provided with the cell and not part of this repository). Its answer is
  written to the PLC and decides the wafer's rack: 1 pass (blue tape), 2 reject (green tape), 3 NO TAPE (fault 4, the cell stops).
- **The edge AI** ([`wafercell/tape_model.py`](../wafercell/tape_model.py)): a ResNet-18 tape classifier trained on
  Isaac Sim images only: no real frame was used to train it. At the bench it decides nothing: its answer is recorded
  next to the PLC's.

This report scores both against what each wafer really was, on the 20 real frames the edge saved during the bench
session of 2026-12-03. Everything below is recomputed by [`tools/image_accuracy.py`](../tools/image_accuracy.py) and
checked by [`tests/test_image_accuracy.py`](../tests/test_image_accuracy.py).

## Result

| | Correct | 95 % interval (exact) | Errors |
|---|---|---|---|
| **Edge AI** (Isaac-Sim-trained, live at the edge) | **20 / 20** | 83–100 % | none; confidence 0.87–0.97 |
| **Cell's HSV colour check** (live, wrote the PLC's verdict) | **17 / 20** | 62–97 % | 3 blue wafers called NO TAPE (c0008 w2, c0013 w1, c0017 w1) |

| Truth ↓ / HSV live → | blue | green | NO TAPE |
|---|---|---|---|
| blue (11) | 8 | 0 | **3** |
| green (9) | 0 | 9 | 0 |

- **No wafer was ever sent to the wrong rack.** Every HSV error was a blue wafer called NO TAPE, which stops the cell
  with fault 4.
- **That costs downtime.** The three fault 4s were latched for 73 s, 86 s and 98 s (`cell.faults`): **26 % of all
  fault time that day** (257 s of 973 s). Two of them also caused the next START to fail. Recovering from a fault 4
  left the M1 Pro away from home, and it went to the carrier empty-handed, giving fault 3 in c0014 and c0018.
- **The AI got all three right** (blue, 0.93–0.95).
- 20 frames are a small sample. 20 / 20 means "at least 83 % at 95 % confidence", not "perfect".

## What was checked before scoring

| Check | Result |
|---|---|
| Each saved frame is the one the edge hashed at capture (SHA-256 in its `image` event) | 20 / 20 |
| Each frame's copy in Azure Blob (uploaded through IoT Hub) has the same hash | 20 / 20 |
| Re-running the model (`tape_cls.onnx`, sha256 `e9948b62fd4a`) on the saved files gives the class probabilities the edge recorded live | 20 / 20, identical to 4 decimals |
| The HSV rule re-run offline on the saved frame gives the live verdict | 19 / 20 (see below) |
| The AI does not read the overlay box | 20 / 20 unchanged. The box was removed (inpainted), then redrawn red, blue, green and white |

**Why the overlay test.** The camera service draws the colour check's region-of-interest (ROI) box on its snapshots,
coloured by its latest verdict. 12 of the 20 frames carry a coloured box, including a red one on each miss; the other 8
show it white (no verdict yet). If the model had learnt to read that box, it would look accurate for the wrong reason.
Its answer stayed the same whether the box was gone or drawn in any colour.

**Why 19 / 20 offline.** The live check votes over 5 raw camera frames. The edge saved one frame, as a JPEG (quality 70),
with the box drawn on it. On that one frame c0011 w1 counts 3,813 blue pixels against the 4,000 needed, so offline it
reads NO TAPE where the live vote said blue. It is a borderline frame, not a different rule. The same margin problem
caused the three real misses.

## Ground truth

[`data/bench3/2026-12-03/image_truth.csv`](../data/bench3/2026-12-03/image_truth.csv) labels each frame with its source:

- **11 frames from the operator's report at the bench.** These name the wafer's colour, for example "NO TAPE on a
  clearly blue wafer" or "the green wafer went back into the carrier".
- **9 frames from the photo itself.**

All 20 photos were also checked by eye. The tape is unmistakably blue or green in every one, and no operator report
disagrees with its photo. Every two-wafer cycle had one blue and one green wafer.

## Why the colour check misses blue

The blue range in `vision_core.py` is H 97–125, S ≥ 120, **V ≥ 200**. The check then needs at least **4,000** such
pixels in the ROI.

The blue tape's median brightness in the ROI is **192–218** across the 11 blue frames, and **192–193 on the three misses**.
So the bound V ≥ 200 sits at the tape's own median. On a slightly darker frame, most of the tape falls below it.

The green range is set differently: its bound (V ≥ 120) sits 31–44 below the green tape's median (151–164), and green
never missed.

![Blue pixels counted as the bound is lowered](img/real_image_v_sweep.png)

| Blue lower V | Fewest blue px on a blue wafer | Blue wafers below 4,000 (offline) | Most blue px on a green wafer |
|---|---|---|---|
| **200 (current)** | 2,696 | 4 of 11 | 0 |
| 190 | 9,568 | 0 of 11 | 0 |
| 180 | 14,478 | 0 of 11 | 0 |
| **170 (proposed)** | 17,069 | 0 of 11 | 0 |
| 150 | 17,561 | 0 of 11 | 0 |
| 120 | 17,826 | 0 of 11 | 0 |
| 100 | 17,888 | 0 of 11 | 30 |

## Recommendation (not applied)

**Lower the blue range's V bound from 200 to 170. Keep everything else in `vision_core.py` unchanged.**

On these frames it does three things:
- **All 11 blue wafers pass.** The fewest pixels is 17,069, more than 4× the 4,000 needed.
- **All 9 green wafers still count 0 blue pixels.**
- **The offline check scores 20 / 20.**

It also makes the blue bound sit below its tape's brightness, the way the green bound already does.

This is a recommendation for the owners of the cell's vision code. This repository reads the cell and does not change it.

Before adopting it, check three limits:
- **The bound was chosen on the same 20 frames it is scored on.** The 20 / 20 above is not an independent test.
- **No frame shows a wafer without tape or an empty carrier.** So the NO TAPE answer (class 3) is untested on real
  images, for both checks.
  - **Why it matters:** on the green-wafer frames, dark parts of the ROI (the black carrier seen through the wafer)
    already fall in the blue hue band, at a median V of 35–66.
  - **The margin:** at a bound of 120 or above none of it counts, and at 100 it adds 30 pixels on one green frame. At 170
    the margin is wide, but a bare wafer and an empty carrier should be checked with `vision_core.py --setup` at the bench
    before the change.
- **One afternoon, one lighting setup.** The same check across a day's light, or after the camera is moved, has not been measured.

## Data and reproduction

[`data/bench3/2026-12-03/`](../data/bench3/2026-12-03/) holds:
- `images/`: the 20 frames as the edge saved them;
- `vision_events.jsonl`: the 20 `image` and 20 `inspection` events as stored in Neon (identity, time and data; the
  register snapshots are left out);
- `image_truth.csv`: the ground truth;
- `image_accuracy.json`: every number in this report.

```powershell
& $py tools\image_accuracy.py                       # scores, HSV re-measurement and sweep (needs opencv)
& $py tools\image_accuracy.py --model <tape_cls.onnx> --azure --json data\bench3\2026-12-03\image_accuracy.json
& $py tools\image_accuracy.py --figure docs\img\real_image_v_sweep.png   # needs matplotlib
```

- **`--model`** re-runs the AI and the overlay test. The 45 MB model is not in this repository.
- **`--azure`** downloads each Blob copy with the read-only container link in `.env` and checks its hash.
- **Which frames:** the edge captured a frame only for wafers that reached the inspection stop. Cycles that faulted
  earlier (c0001, c0003–c0005, c0009, c0014, c0015, c0018, c0019) have no frame. c0013 and c0017 stopped at their first
  wafer's NO TAPE, so their second wafer has no frame.
