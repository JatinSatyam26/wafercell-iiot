# Bench 3 events (recorded by this project's edge node)

Events from the real wafer cell, bench 3 (Micro850 PLC at 192.168.10.10), read by `edge/edge_node.py`
over read-only Modbus TCP (FC01/FC03, 100 ms polling). One JSON event per line, schema
`schemas/wafercell.event.v1.json`. The PLC program and the robot bridges are the
work of Alonso Preciado Martinez; this project only reads the PLC.

The files form one stream for edge01. Timestamps are UTC (`ts_edge`); local time at the bench was UTC-7.

- **2026-11-30 and 2026-12-01 (seq 1-45 and 46-180)** were rebuilt by `tools/rederive.py` from the raw polls the edge
  logged at the bench (`--raw-log`), using the current `wafercell/derive.py`. The live outbox of these sessions holds
  the same observations, derived by older versions of the edge logic. It numbered them 1-191, so the live edge went
  on at 192 and **seq 181-191 are not used** (`cell.ingest_status` counts them as missing: nothing was lost).
- **2026-12-03 (seq 192-515)** is exactly what the edge sent that day, already with the current logic. It is identical
  to the rows stored in Neon. The tests check that replaying the day's raw polls (`tests/fixtures/`) gives the same
  300 PLC-derived events, register snapshots included. The `delivery` events (seq 499-515) were added after the
  session by `tools/backfill_deliveries.py` from the same raw log, and each says so in `data.derived`.

| Day | Events | Cycles started | Completed OK |
|---|---|---|---|
| 2026-11-30 | 45 | 4 | 0. Three ended in fault 3 (wafer not detected in the carrier); the fourth was still running when the edge was stopped |
| 2026-12-01 | 135 | 10 | 2 OK (`c0006`, `c0010`), each 82 s: one wafer passed to the blue rack, one rejected to the black rack |
| 2026-12-03 | 324 | 20 | 8 OK per the PLC (81.9-89.1 s), but in 3 of them a wafer never reached its rack (see below); 12 faulted |

What the faulted STARTs on 2026-12-01 were:
- `c0001`: the edge joined while fault 3 from the day before was still active. A PLC program download
  during it reset the PLC's pass/reject counters (`counters_reset: true`).
- `c0002`: the M1 Pro bridge reported status 99 at its first job (fault 1). The robot showed
  controller error 22.
- `c0003`, `c0004`: after a fault reset in the middle of a pick, the PLC assumed the M1 still held a
  wafer and sent a place job first. Both ended in fault 6. `c0004` was run with the M1 bridge stopped,
  on purpose: a reset in that state clears the PLC's assumption.
- A later START (22:11:51 UTC) faulted during homing, before any load step, so it is not counted as a
  cycle. A second client on the M1 Pro's dashboard port had dropped the bridge's connection (fault 1).
- `c0005`, `c0007`, `c0008`, `c0009`: fault 3. The wafer stayed on the rim of the carrier pocket. The
  same code and taught points placed it correctly in `c0006` and `c0010`. The cause was not found on
  the day.

`yellow_level` on `wafer_start` is the level of the last pick the PLC commanded before that wafer was
loaded.

## 2026-12-03

A session of about two hours (cycles from 13:50 to 15:45), with one blue-tape and one green-tape wafer per START, the camera's frames saved by the edge
(`--camera-url`, `--image-model`), and an operator noting what the cell did. Local times (MST).

| START | Local | Result | What happened |
|---|---|---|---|
| `c0001` | 13:50 | fault 6 | Operator-induced: the operator touched the M1 Pro's fork, its collision stop triggered, the M1 bridge crashed and the PLC raised fault 6 |
| `c0002` | 13:58 | OK | |
| `c0003`-`c0005` | 14:00-14:04 | fault 3 ×3 | The wafer was not detected in the carrier. `c0005` carried the blue wafer, so this is not specific to one wafer |
| `c0006` | 14:10 | OK | The blue wafer was not pushed fully into yellow level 1, so the PLC took level 2 (green) first |
| (none) | 14:16 | fault 2 | Yellow rack empty: the wafers put back were not pushed in far enough to reach the rack sensors |
| `c0007` | 14:17 | OK | |
| `c0008` | 14:20 | fault 4 | Wafer 1 (green) rejected. Wafer 2 was blue, but the colour check said NO TAPE (the AI said blue) |
| `c0009` | 14:23 | fault 3 | |
| `c0010` | 14:25 | OK | |
| `c0011` | 14:28 | OK per the PLC | **The green wafer fell back into the carrier.** The black rack never saw it; the PLC still counted the reject |
| `c0012` | 14:39 | OK per the PLC | **The blue wafer fell back into the carrier.** The blue rack never saw it; the PLC still counted the pass |
| `c0013` | 14:57 | fault 4 | The colour check said NO TAPE on the blue wafer 1 (the AI said blue) |
| `c0014` | 15:02 | fault 3 | Setup-induced: after the fault-4 recovery the M1 Pro was not at home, skipped the pick and went to the carrier empty-handed |
| `c0015` | 15:10 | fault 3 | The M1 Pro started from home and placed the wafer, but the carrier sensor did not see it within 5 s |
| `c0016` | 15:13 | OK per the PLC | The blue wafer was delivered. **The green wafer fell back into the carrier** |
| `c0017` | 15:23 | fault 4 | The colour check said NO TAPE on the blue wafer 1 (the AI said blue) |
| `c0018` | 15:37 | fault 3 | Setup-induced, as `c0014`: the M1 Pro was not brought home after the fault-4 recovery |
| `c0019` | 15:41 | fault 3 | As `c0015`: started from home, wafer placed, not seen by the carrier sensor |
| `c0020` | 15:44 | OK | Both delivered. The green wafer caught on the carrier for 2.8 s first |

- **Silent drops (`c0011`, `c0012`, `c0016`).** The operator's observation at the bench: on the Pro 600 side, the
  carrier's curved edge catches the wafer's edge, so the suction cup cannot lift it cleanly. Nothing in the PLC
  program checks the rack after a sort; the edge's delivery check (`cell.deliveries`) flags exactly these three.
- **False NO TAPE (`c0008`, `c0013`, `c0017`).** Every time on a blue wafer, and the edge AI was right each time. The
  measured cause and a proposed threshold are in [`docs/REAL_IMAGE_ACCURACY.md`](../../docs/REAL_IMAGE_ACCURACY.md).
- **Fault 3.** 8 that day. Two were setup-induced (`c0014`, `c0018`). The cause of the other six was not found,
  as on Dec 1; `c0015` and `c0019` failed even with the M1 Pro started from home and a freshly started bridge.
- **Edge restarts.** The edge started at 13:35 (twice), restarted at 15:20 under the same run (cycle numbers went on),
  and once more at 17:28 for the backfill, with no cycles after it. Each start is an `edge_start` event.
- The Pro 600's vacuum-present input stayed 0 even on good picks, so it cannot confirm a pick.

What to do about each failure is in [`docs/RUNBOOK.md`](../../docs/RUNBOOK.md).

### Real wafer images

[`2026-12-03/images/`](2026-12-03/images/) holds the 20 frames the edge captured at the inspection stop that day.
[`2026-12-03/image_truth.csv`](2026-12-03/image_truth.csv) says what each wafer really was (from the operator's report
at the bench, or from the photo), and `image_accuracy.json` holds the results of
[`tools/image_accuracy.py`](../../tools/image_accuracy.py). The report is
[`docs/REAL_IMAGE_ACCURACY.md`](../../docs/REAL_IMAGE_ACCURACY.md).
