# Results on the real cell (bench 3)

Back to the [README](../README.md). Every number comes from the SQL views in [`sql/cloud_schema.sql`](../sql/cloud_schema.sql).

![Grafana dashboard, bench 3, 2026-12-03 13:40-15:50 MST](img/grafana_bench3_dec3.png)

*Grafana, real bench-3 data, 2026-12-03 13:40–15:50 MST: 20 STARTs, 8 completed OK per the PLC and 12 faulted. OEE 16.3 % =
51.7 % × 78.6 % × 40.0 % (a test session: the bench mostly waited for people, and half the wafers carried the reject tape on
purpose). The downtime Pareto puts fault 3 first. The two tables at the bottom show the three sorts no rack sensor confirmed
(c0011, c0012, c0016) and the three images where the edge AI said blue while the cell's colour check said NO TAPE (c0008,
c0013, c0017). Every number comes from the SQL views; Grafana only draws them.*

![Grafana dashboard, bench 3, 2026-12-01 15:20-15:45 MST](img/grafana_bench3.png)

*Grafana, real bench-3 data, 2026-12-01 15:20–15:45 MST (the dashboard before the OEE, Pareto, image and delivery panels). It shows two complete cycles (82.3 s and 82.0 s: one wafer passed to the
blue rack, one rejected to the black rack) around three fault-3 attempts (the wafer stayed on the carrier pocket's rim), plus
the SEMI E10 states and the PLC step timeline.*

| Measure | Value | Source |
|---|---|---|
| Starts recorded on bench 3 (2026-11-30, 2026-12-01, 2026-12-03) | 34: 10 completed OK per the PLC (in 3 of them a wafer never reached its rack, see below), 23 faulted, 1 cut off when the edge stopped | [`data/bench3/`](../data/bench3/README.md) |
| Complete two-wafer cycle | 81.9-89.1 s (10 cycles) | `cell.cycles` |
| Availability, 2026-12-01 21:30–22:43 UTC | 74.2 % (MTTR 60.2 s). The first version of this page said 74.4 %, computed on the Dec 1 events as the live edge first derived them; the published file was later rebuilt from the raw polls, and `cell.kpi()` on it gives 74.15 % | `cell.kpi()` |
| OEE, same window (ISO 22400-2: availability × performance × quality) | 5.5 % = 25.7 % × 42.8 % × 50.0 %. A test session, not production: the bench mostly waited for people between starts, and half the wafers carried the reject tape on purpose | `cell.kpi()`, ideal 41.0 s per wafer (half the fastest measured complete cycle) |
| Downtime by fault code, all three bench days | Fault 3 (wafer not detected in the carrier): 15 faults, 1,950 s, **60 %** of all downtime (≈ 48 wafers at the ideal rate). Fault 6 (M1 Pro did not report done): 30 %. Fault 4 (vision found no tape; every one on 2026-12-03 was a blue wafer the colour check missed): 8 %. Faults 1, 2 and 5: 2 % | `cell.fault_pareto()` |
| Wafers the PLC counted as sorted that never reached their rack (bench 3, 2026-12-03) | **3 of 17 sorts** (c0011, c0012, c0016). Each time, the Pro 600 lifted the wafer, it caught on the carrier's curved edge and fell back, and the PLC still logged the cycle OK. The edge's delivery check flags exactly these 3 and agrees with the operator on every sort they reported | `cell.deliveries`, [Delivery check](IMAGES_AND_DELIVERY.md#delivery-check-silent-sort-failures) |
| Tape check on 20 real wafer images (bench 3, 2026-12-03) | **Edge AI 20 / 20** (trained on Isaac Sim images only; 95 % interval 83–100 %). The cell's HSV colour check, which sets the PLC verdict, **17 / 20**: the 3 errors were blue wafers called NO TAPE (fault 4, 26 % of that day's fault time), never a wrong rack. Cause measured: the blue range's bound V ≥ 200 sits at the tape's own median brightness. Proposed: V ≥ 170 (not applied) | [Real-image report](REAL_IMAGE_ACCURACY.md) |
| Edge → Azure IoT Hub → Neon, per event | 1.3–1.5 s (measured by the ingestor on the laptop clock) | `cloud_ingest.py` log |
| Events lost or duplicated in the cloud | 0 lost, 0 duplicated: 504 events, seq 1-515, each stored once. `cell.ingest_status` shows `missing_seqs` = 11: seq 181-191 were never used in the published stream (the 2026-12-01 events were rebuilt from the raw polls as 180 events, while the live edge had numbered 191 and went on at 192; see [`data/bench3/`](../data/bench3/README.md)) | `cell.ingest_status` |
| Writes sent to the PLC by the edge | 0. The client has no write method. A packet capture (pktmon, port 502, 2026-11-30 19:38–21:09 MST) shows the edge's connections sent 45,223 FC01 and 271,292 FC03 requests and nothing else | [`wafercell/modbus_ro.py`](../wafercell/modbus_ro.py), [`tools/count_modbus_fc.py`](../tools/count_modbus_fc.py) |
| Polling error vs the stand-in PLC's true-time log (120 STARTs, 4 pollers at once) | Done state (≈158 ms) caught 100 / 65 / 32 / 17 % at 100 / 250 / 500 / 1000 ms, matching min(1, dwell/period); p95 timestamp error under one period | [`data/campaign_2026-12-02/`](../data/campaign_2026-12-02/README.md) |
| AI assistant, 30 frozen questions on the real bench-3 events (10 lookups, 10 KPIs, 5 explanations, 5 refusals) | 30 / 30 correct with cited rows; every request to act declined. Questions drafted by the model and frozen by the author; one run of one model | [`eval/`](../eval/scores.json) |

What the faulted starts were, one by one, is in [`data/bench3/README.md`](../data/bench3/README.md). What is tested
automatically, and what is not claimed, is in [`docs/VALIDATION.md`](VALIDATION.md). Earlier offline tests
(broker and ingestor outages, polling-capture scoring) are under [Earlier tests](SECURITY.md#earlier-tests).
