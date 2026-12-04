# Runbook: the failures seen on bench 3

What went wrong on the real cell on 2026-11-30, 2026-12-01 and 2026-12-03, how to recognise each failure in the data,
and what the operator did about it. It is built from the recorded events and from what the operator saw at the bench
(every START of 2026-12-03 is described in [`data/bench3/README.md`](../data/bench3/README.md)).

This project only reads the cell. Every action below is taken by the operator at the cell, through the cell's own
HMI, PLC and robot bridges (by Alonso Preciado Martinez); nothing in this repository moves anything.

## At a glance (3 bench days, 34 STARTs, 10 completed OK per the PLC)

| Failure | How it shows | Count | Fault time | Cause |
|---|---|---|---|---|
| [Fault 3: wafer not seen in the carrier](#1-fault-3-wafer-not-detected-in-the-carrier) | fault 3 at step 2 | 15 (2 setup-induced) | 1,950 s, **60 %** | not found |
| [M1 Pro left away from home](#2-the-m1-pro-is-not-at-home-at-start) | fault 3 seconds after START, M1 went to the carrier empty-handed | 2 (`c0014`, `c0018`) | counted in fault 3 | recovery skipped |
| [False NO TAPE on a blue wafer](#3-fault-4-no-tape-on-a-wafer-that-has-tape) | fault 4 at step 7; the edge AI says blue | 3 | 258 s, 8 % | colour-check threshold at the tape's brightness |
| [Wafer falls back into the carrier](#4-silent-drop-the-pro-600-loses-the-wafer) | **no fault**: the PLC logs OK; `deliveries` says `not_confirmed` | 3 of 17 sorts | none (invisible to the PLC) | carrier edge catches the wafer (operator observation) |
| [Fault 6: M1 Pro not done in time](#5-the-other-faults) | fault 6 | 4 | 983 s, 30 % | a fault reset mid-pick (2), the operator touching the M1 (1), not recorded (1) |

Fault time is from `cell.fault_pareto()` over edge01's three bench days (3,263 s in all).

**Two rules before any recovery:**
- **Only one client on the M1 Pro's dashboard port (29999).** Opening DobotStudio, or running a second script,
  while the M1 bridge runs drops the bridge and faults the cell. Stop the bridge first.
- **After a fault, bring the M1 Pro home before the next START.** See section 2.

## 1. Fault 3: wafer not detected in the carrier

**What happens.** The M1 Pro places the wafer in the carrier, and the carrier's sensor does not see it within the PLC's
time (about 5 s), so the PLC stops at step 2 with fault 3.

**In the data:** `list_faults` or `cell.faults`, code 3, `at_step` 2. The fault's register snapshot shows
`disk_in_carrier = 0`. Ask the assistant "why did c0015 fault?".

**What the operator did:**
1. Took the wafer off the carrier (or the pocket's rim) and put it back on the yellow rack, **pushed fully in**: a
   wafer that is not fully in is not seen by the rack sensor (fault 2 on 2026-12-03, and the wrong level picked in `c0006`).
2. Reset the fault.
3. Brought the M1 Pro home (section 2) before the next START.

**Cause: not found.** On 2026-12-01 the wafer was left on the rim of the carrier pocket. On 2026-12-03, `c0015` and
`c0019` failed with the M1 Pro started from home and a freshly started bridge, while the same code and taught points
placed the wafer correctly in 11 other STARTs that day. It is intermittent and documented, not diagnosed.

## 2. The M1 Pro is not at home at START

**What happens.** A fault 4 recovery (section 3) left the M1 Pro away from its home pose. At the next START it skipped
the pick and went to the carrier with nothing on its fork, so the carrier stayed empty and the PLC raised fault 3. It
happened both times a fault 4 was followed by a START without a recovery move (`c0013` → `c0014`, `c0017` → `c0018`).

**In the data:** a fault 3 that comes **right after** a fault 4 in the previous cycle; in `c0014` the fault came
15 s after START (`cycle_timeline`).

**What to do:** after every fault 4, and whenever the M1 Pro is not visibly at home:
1. Stop the M1 bridge (rule above: one client on port 29999).
2. Run the M1 recovery move: `py m1_b10_bench3.py --recover`. It lifts the fork straight up to home height, then makes a
   joint move to HOME at low speed, and asks for ENTER before each of the two moves.
3. Start the M1 bridge again, then press START.

Count these as setup-induced, not as cell failures: the fault-3 statistics above say how many were.

## 3. Fault 4: NO TAPE on a wafer that has tape

**What happens.** The cell's colour check found too few blue pixels on a blue wafer and reported NO TAPE, which stops
the cell at step 7. All three on 2026-12-03 were blue wafers; green never missed, and no wafer was sent to the wrong rack.

**In the data:** fault 4 at step 7. `show_wafer_image` for that wafer shows the frame with `plc_verdict` NO TAPE,
`ai_label` blue (0.93-0.95 on all three) and `needs_review` true. The picture shows the tape.

**What the operator did:**
1. Removed the wafer from the carrier.
2. Reset the fault, then HOME CONVEYOR (the carrier travelled home, 8.4 s on `c0008`).
3. Brought the M1 Pro home (section 2). Skipping this caused the next START's fault 3 twice.

**Cause, measured:** the blue range's lower brightness bound (V ≥ 200) sits at the blue tape's own median brightness
(192-218 on 11 real frames), so on a slightly darker frame most of the tape stops counting. Proposed fix, for the
owners of the vision code: V ≥ 170, after checking a bare wafer and an empty carrier. Details and limits:
[`REAL_IMAGE_ACCURACY.md`](REAL_IMAGE_ACCURACY.md).

## 4. Silent drop: the Pro 600 loses the wafer

**What happens.** After inspection the Pro 600 lifts the wafer out of the carrier to sort it. Three times on 2026-12-03
the wafer caught on the carrier, fell back into it, and the Pro 600 still reported its job done. **The PLC logged the
cycle OK and counted the wafer as passed or rejected**, although the wafer never reached the rack (in `c0011` the
carrier went home with it).

**In the data:** nothing in the PLC's own fault or counters. The edge's delivery check finds it:
`deliveries` (or `cell.deliveries`) shows `not_confirmed` (no sensor of the target rack switched on within 3 s of the
sort's end), usually with `fell_back` true (the carrier sensor saw the wafer again after the pick). Ask "did every
wafer reach its rack today?". On 2026-12-03: `c0011` and `c0016` (green, black rack) and `c0012` (blue, blue rack).

**What to do:** check the carrier and the target rack whenever `deliveries` reports `not_confirmed`, take the wafer
out of the carrier before the next START, and correct the day's pass/reject count by hand: the PLC's count includes it.

**Cause (operator observation, 2026-12-03 15:15):** on the Pro 600's side the carrier has a curved edge that catches the
wafer's edge, so the suction cup cannot lift the wafer cleanly. A mechanical interference between carrier and wafer,
not a vision or PLC problem. Not fixed: no hardware was changed. A catch is not always a loss: in `c0020` the wafer
caught for 2.8 s and was still delivered.

The Pro 600's vacuum-present input stayed 0 even on good picks, so it cannot confirm a pick; the rack sensors can.

## 5. The other faults

| Code | Seen | What it was |
|---|---|---|
| 6 (M1 Pro did not report done in time) | 1 on 11-30, 2 on 12-01, 1 on 12-03 | 12-01 (`c0003`, `c0004`): after a fault reset in the middle of a pick the PLC assumed the M1 still held a wafer (see [`data/bench3/README.md`](../data/bench3/README.md)). 12-03 (`c0001`): the operator touched the M1's fork, its collision stop triggered and the M1 bridge crashed. 11-30 (`c0001`): cause not recorded |
| 1 (a device reported status 99) | 2 on 12-01 | the M1 bridge's first job failed (controller error 22), and a second client on the M1's dashboard port dropped the bridge's connection |
| 5 (carrier did not return to the load point) | 2 on 12-01 | both outside a cycle, 13 s apart; not investigated |
| 2 (yellow rack empty) | 1 on 12-03 | wafers put back by hand were not pushed in far enough to reach the rack sensors |
