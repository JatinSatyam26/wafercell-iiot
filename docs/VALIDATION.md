# Validation and scope

What is checked automatically, what was checked by hand on the real cell, and what is not claimed.

## Automated tests (`tests/`, run by GitHub Actions on every push)

```powershell
& $py -m pip install -r requirements-dev.txt -r assistant\requirements.txt
$env:TEST_DATABASE_URL = "postgresql://postgres@127.0.0.1:55432/postgres"   # any throwaway PostgreSQL
& $py -m pytest -q tests
```

Without `TEST_DATABASE_URL` the SQL tests are skipped, and the rest still run. They never touch the real cell, Azure or Neon.

| Area | What is tested | Data |
|---|---|---|
| Edge event logic ([`derive.py`](../wafercell/derive.py)) | Replaying **1,365 real polls** from bench 3 (2026-12-01 22:22–22:43 UTC) gives the cycles seen at the bench: two complete 82 s cycles (pass → blue, reject → black), three fault-3 cycles, and a cycle the edge joined while faulted, which ends as a fault. Rack levels, inferred skipped steps, a homing-only START (not a cycle), a vision register changing outside a cycle (not an inspection), counters that go back (reported, not subtracted), and cycle numbers continuing after an edge restart | `tests/fixtures/` (real) and hand-made snapshots |
| Delivery check ([`derive.py`](../wafercell/derive.py)) | Replaying **every poll of 2026-12-03** (20 cycles, 17 sorts) flags exactly the three wafers the operator saw fall back (c0011, c0012, c0016), while the PLC counted all three as sorted; every other sort is `delivered`, including one that caught on the carrier for 2.8 s and was still delivered. Hand-made: a second wafer for the same rack is checked on the free level, a full rack, a fault during the sort and a lost PLC give `cant_verify`, and a fault in the next cycle does not hide a missing wafer | `tests/fixtures/` (real) and hand-made snapshots |
| Read-only client | The Modbus client exposes no write method | |
| Outbox | Numbering, validation, ack, requeue. An invalid event rolls back the whole batch | Real events |
| Azure link | Device SAS token signed with the device key; the ISA-95 topic carried as a message property | |
| Ingestor | Valid events stored; bad JSON, schema failures, and **an event whose edge_id is not the device the hub authenticated** are rejected | Real events, fake DB |
| Cloud SQL | Loading the published 180 events twice stores each once. Tested on real data: cycle and wafer views, fault counts, a fault latched across an edge restart counted once with only observed time, **OEE = A × P × Q**, the ideal-time parameter, and the downtime Pareto (shares sum to 1, largest first) | `data/bench3/` in PostgreSQL 17 |
| Read-only database login | Can read views and call the functions; `DELETE` is refused by the database | |
| Wafer images | One capture per wafer, only at the inspection stop (steps 7–9). Hash, size, blob name and model answer recorded; the `image` event is schema-valid; a missing camera does not disturb the cycle data. IoT Hub file-upload protocol (request → PUT with the hub's link → completion notice); the upload queue retries after a failure. The stand-in camera draws enough tape for the cell's colour check and labels its frames synthetic. `cell.wafer_images` flags disagreement and low confidence. `cell.deliveries` lists the three silent failures of the 2026-12-03 replay | Local camera server, fake hub, real replay |
| Real-image accuracy ([`image_accuracy.py`](../tools/image_accuracy.py)) | On the **20 committed real frames of 2026-12-03**: each file matches the hash the edge recorded; the edge AI scores 20 / 20 and the cell's colour check 17 / 20 against the ground truth (every miss a blue wafer called NO TAPE); the colour check's rule re-run offline reproduces 19 of the 20 live verdicts (the other frame is 187 pixels short of the threshold); the three misses are the darkest blue frames; the proposed bound V ≥ 170 passes all 11 blue frames and counts no blue on the 9 green ones; the committed results file matches a fresh run | `data/bench3/2026-12-03/` (real) |
| AI assistant (MCP) | `run_select` refuses anything but one SELECT before it reaches a database; every tool is declared read-only; `show_wafer_image` reports whether the image's SHA-256 matches the edge's hash (a changed image is flagged, not hidden) | |

## Checked by hand on the real cell

- Bench 3, 2026-11-30 and 2026-12-01: 14 starts, including 2 complete two-wafer cycles (82.3 s and 82.0 s), recorded end to end (edge → Azure IoT Hub → Neon → Grafana). See [`data/bench3/README.md`](../data/bench3/README.md).
- Packet capture (2026-11-30): the edge sent only Modbus function codes 01 and 03 to the PLC.
- Edge → Azure IoT Hub → Neon latency 1.3–1.5 s per event (simulator run, laptop clock).
- Agent evaluation: 30 questions answered through the read-only MCP tools ([`eval/`](../eval/)).
- Wafer images, 2026-12-03, simulator with synthetic frames: captured at step 7, classified at the edge, uploaded
  through Azure IoT Hub to the private container, listed in `cell.wafer_images`, and returned by the assistant with the
  hash verified.
- Wafer images, 2026-12-03, **real** bench session: 20 frames captured live at the inspection stop and uploaded through
  IoT Hub. By hand: every Azure copy's hash matches the edge's (20 / 20), re-running the model on the saved files gives
  the probabilities recorded live (20 / 20), and the model's label is unchanged with the ROI box removed or redrawn in
  any colour (20 / 20). Ground truth from the operator's report (11) or the photo (9). See
  [`REAL_IMAGE_ACCURACY.md`](REAL_IMAGE_ACCURACY.md).
- Delivery check, 2026-12-03, live on the simulator with two injected drops (`sim/fake_plc.py --drop`): both reported
  `not_confirmed` 3 s after the PLC logged the cycle OK (one to the black rack, one to the blue rack with level 1
  already holding the cycle's first wafer), through Azure IoT Hub to Neon and the assistant's `deliveries` tool.
  The first simulator run found a bug (an occupied level made the whole rack unverifiable), fixed before this run.

## Not claimed

- **Fault 3's cause.** It was intermittent with the same code and taught points, and it is documented, not diagnosed.
- **OEE as a production figure.** The bench was run for testing, not production. Performance uses an ideal time per wafer (41.0 s, half of the fastest measured complete cycle). That is a parameter, not the cell's design rate.
- **The edge AI's accuracy beyond these 20 frames.** 20 / 20 on real frames from one afternoon and one lighting setup
  gives a 95 % interval of 83–100 %. No real frame showed a wafer without tape or an empty carrier, so neither check's
  NO TAPE answer is tested on real images.
- **The colour-check threshold fix.** V ≥ 170 is a recommendation, chosen on the same 20 frames it is scored on. It is
  not applied: the cell's vision code is not part of this project.
- **Wafers lost in the Pareto.** This is downtime divided by the ideal time per wafer: an estimate, not a count.
- **Not tested here:** live broker or Azure outages longer than the tests in the README, high availability, long-term drift, and any write path to the cell. There is no write path, by design.
