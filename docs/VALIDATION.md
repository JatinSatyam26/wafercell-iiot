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
| Outbox | Numbering, validation, ack, requeue. An invalid event rolls back the whole batch. Re-sending the published files ([`jsonl_to_outbox.py`](../tools/jsonl_to_outbox.py), `keep_seq`) keeps every published seq, the unused 181-191 included; files out of date order are refused and leave no outbox behind | Real events |
| Azure link | Device SAS token signed with the device key; the ISA-95 topic carried as a message property | |
| Ingestor | Valid events stored; bad JSON, schema failures, and **an event whose edge_id is not the device the hub authenticated** are rejected. A plain MQTT message (`--broker local` or `emqx`, no device id) is stored: since 994ff07 the ingestor crashed on it and kept running with a dead thread. The live E2E below found it; the ingestor now exits non-zero if its thread dies | Real events, fake DB |
| Cloud SQL | Loading the 180 published events of 2026-11-30 and 2026-12-01 twice stores each once. Tested on real data: cycle and wafer views, fault counts, a fault latched across an edge restart counted once with only observed time, **OEE = A × P × Q**, the ideal-time parameter, and the downtime Pareto (shares sum to 1, largest first) | `data/bench3/` in PostgreSQL 17 |
| 2026-12-03 dataset ([`events.jsonl`](../data/bench3/2026-12-03/events.jsonl)) | The day's 324 events as the edge sent them (seq 192-515, schema-valid, one run); the 17 `delivery` events are labelled as derived after the session. **Replay:** the 300 events derived from the PLC (everything except `edge_start` and `image`) are exactly what the current `derive.py` makes of the day's raw polls, register snapshots included. **SQL on all 504 events:** `ingest_status` = 504 events, seq 1-515, 11 unused; and for 2026-12-03: 8 OK and 12 faulted cycles, OK cycles 81.9-89.1 s; faults 3 ×8, 4 ×3, 2 ×1, 6 ×1, with fault 4 = 257.5 of 972.7 s; 14 delivered, 3 not confirmed; 20 images, 17 agreeing | `data/bench3/` and `tests/fixtures/` (real) in PostgreSQL 17 |
| E10 intervals in time order ([`cloud_schema.sql`](../sql/cloud_schema.sql)) | On all 504 events, no interval is negative or overlaps the next, and each run's intervals add up to its span. On 2026-12-03 seq order is not time order: an `image` event carries its capture time, just before the inspection sent ahead of it, and the 17 `delivery` events were derived after the session. Removing those 37 events leaves the day's productive, standby and down time unchanged (productive 1,043.2 s). Until this fix the view followed seq order, and Neon reported 20,049 s productive for the roughly two-hour session; fixed in Neon too. The Nov 30 and Dec 1 events are in time order, so their KPIs did not change | `data/bench3/` (real) in PostgreSQL 17 |
| Grafana dashboard ([`setup_grafana.py`](../tools/setup_grafana.py)) | The committed JSON is what the script builds; no two panels overlap; every query is a single SELECT on schema `cell`, filtered by the chosen edge. Every panel's SQL, run on all 504 real events over the default range (2026-12-03 session), returns data, and the new panels show OEE 16.3 % (51.7 % × 78.6 % × 40.0 %), 3 sorts not confirmed, 3 images to review, and the Pareto with fault 3 first (57.6 %) | `data/bench3/` (real) in PostgreSQL 17 |
| Read-only database login | Can read views and call the functions; `DELETE` is refused by the database | |
| Wafer images | One capture per wafer, only at the inspection stop (steps 7–9). Hash, size, blob name and model answer recorded; the `image` event is schema-valid; a missing camera does not disturb the cycle data. IoT Hub file-upload protocol (request → PUT with the hub's link → completion notice); the upload queue retries after a failure. The stand-in camera draws enough tape for the cell's colour check and labels its frames synthetic. `cell.wafer_images` flags disagreement and low confidence. `cell.deliveries` lists the three silent failures of the 2026-12-03 replay | Local camera server, fake hub, real replay |
| Real-image accuracy ([`image_accuracy.py`](../tools/image_accuracy.py)) | On the **20 committed real frames of 2026-12-03**: each file matches the hash the edge recorded; the edge AI scores 20 / 20 and the cell's colour check 17 / 20 against the ground truth (every miss a blue wafer called NO TAPE); the colour check's rule re-run offline reproduces 19 of the 20 live verdicts (the other frame is 187 pixels short of the threshold); the three misses are the darkest blue frames; the proposed bound V ≥ 170 passes all 11 blue frames and counts no blue on the 9 green ones; the committed results file matches a fresh run | `data/bench3/2026-12-03/` (real) |
| AI assistant (MCP) | `run_select` refuses anything but one SELECT before it reaches a database; every tool is declared read-only; `show_wafer_image` reports whether the image's SHA-256 matches the edge's hash (a changed image is flagged, not hidden) | |

## Checked by hand on the real cell

- Bench 3, 2026-11-30, 2026-12-01 and 2026-12-03: 34 starts, 10 completed OK per the PLC (81.9-89.1 s; in 3 of them a
  wafer never reached its rack), 23 faulted, 1 cut off, recorded end to end (edge → Azure IoT Hub → Neon; Grafana for
  the first two days). The operator's notes for every START of 2026-12-03 are in
  [`data/bench3/README.md`](../data/bench3/README.md), and the facts in [`RUNBOOK.md`](RUNBOOK.md) were checked against Neon.
- Sample data through the pipeline, 2026-12-03 (offline): the three published day files → `jsonl_to_outbox.py`
  (504 events, seq 1-515) → `edge_node.py --drain-only` → local MQTT broker → `cloud_ingest.py` → a fresh PostgreSQL 17
  database. 504 inserted, 0 duplicates, 0 rejected. Every `edge01` view was then compared with Neon row by row: events,
  cycles, wafers, faults, deliveries, wafer images, `ingest_status` (504, 1-515, 11 unused) and `fault_pareto` are
  identical. `e10_intervals` and `kpi` are identical except the last, still-open interval, which by design ends at the
  edge's latest status message (here, the replay's). An earlier attempt of this run found the plain-MQTT bug above. Broker
  redelivery after an ingestor restart was not shown in this run.
- Grafana Cloud dashboard, 2026-12-03: uploaded with `setup_grafana.py`. All 24 panels' queries run through Grafana's
  own query API (its macros, the `grafana_ro` login) over the Dec 3 session with no errors and no empty panel, and the
  live dashboard equals the committed JSON. The screenshot in the README was rendered by Grafana from that dashboard.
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
- **Not tested here:** live broker or Azure outages longer than the tests in [SECURITY.md](SECURITY.md#earlier-tests), high availability, long-term drift, and any write path to the cell. There is no write path, by design.
