# Bench 3 events (recorded by this project's edge node)

Events from the real wafer cell, bench 3 (Micro850 PLC at 192.168.10.10), read by `edge/edge_node.py`
over read-only Modbus TCP (FC01/FC03, 100 ms polling). One JSON event per line, schema
`schemas/wafercell.event.v1.json`. The PLC program and the robot bridges are the
work of Alonso Preciado Martinez; this project only reads the PLC.

The files (seq 1-45 and 46-180, one stream for edge01) are rebuilt by `tools/rederive.py` from the raw polls the edge logged at the bench
(`--raw-log`), using the current `wafercell/derive.py`. The live outbox of these sessions holds the
same observations, derived by older versions of the edge logic. Timestamps are UTC (`ts_edge`); local
time at the bench was UTC-7.

| Day | Events | Cycles started | Completed OK |
|---|---|---|---|
| 2026-11-30 | 45 | 4 | 0. Three ended in fault 3 (wafer not detected in the carrier); the fourth was still running when the edge was stopped |
| 2026-12-01 | 135 | 10 | 2 OK (`c0006`, `c0010`), each 82 s: one wafer passed to the blue rack, one rejected to the black rack |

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

## 2026-12-03: real wafer images

[`2026-12-03/`](2026-12-03/) holds the 20 frames the edge captured at the inspection stop that day (`images/`).
It also holds the `image` and `inspection` events as stored in Neon, without the register snapshots (`vision_events.jsonl`), what each
wafer really was (`image_truth.csv`: from the operator's report at the bench, or from the photo), and the results of
[`tools/image_accuracy.py`](../../tools/image_accuracy.py) (`image_accuracy.json`). The report is
[`docs/REAL_IMAGE_ACCURACY.md`](../../docs/REAL_IMAGE_ACCURACY.md).
