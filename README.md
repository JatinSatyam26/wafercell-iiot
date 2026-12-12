# wafercell-iiot

[![tests](https://github.com/JatinSatyam26/wafercell-iiot/actions/workflows/tests.yml/badge.svg)](https://github.com/JatinSatyam26/wafercell-iiot/actions/workflows/tests.yml)

**Ask the Robot Cell: a read-only, five-layer IIoT pipeline for a two-robot wafer-handling cell.**

MFG 598 Industrial Internet of Things, Arizona State University, Fall 2026 (Dr. Farhad Ameri). Group project,
done individually with the instructor's approval, by Jatin Satyam.

## Summary

A wafer-handling cell is run by a PLC, and its state exists only in the PLC's registers. When the cell faults, nobody
can see afterwards what happened, for how long, or how often. This project adds the missing data layers without
touching the cell's control. An edge gateway reads the Micro850 PLC over **Modbus TCP, read-only**, every 100 ms,
and turns the register values into a few events per wafer: steps, cycles, camera verdicts, faults and SEMI E10
machine states. The events go over **MQTT with TLS to Azure IoT Hub** and are stored once each in **Neon
PostgreSQL**, where SQL views compute KPIs such as availability, MTTR, cycle time and OEE. A **Grafana Cloud**
dashboard shows them, and a **read-only MCP server** lets an AI assistant answer questions like "why did cycle 7
fault?" from the stored rows. On the real cell (bench 3, three days) it recorded 34 starts, including 10 complete
two-wafer cycles of 82-89 s. Each event reached the cloud database in about 1.4 s.

**See it:** [slides](docs/presentation/final_presentation.pdf) · [2-minute demo video](docs/presentation/demo_video.mp4) · [all presentation files](docs/presentation/)

## Quick start (offline, five minutes, no accounts)

You need Windows 10/11, Python 3.13 and Git. This runs the whole edge on your PC, using a stand-in PLC and a local
MQTT broker.

**1. Install**

```powershell
git clone https://github.com/JatinSatyam26/wafercell-iiot.git
cd wafercell-iiot
python -m venv $env:USERPROFILE\venvs\wafercell
& $env:USERPROFILE\venvs\wafercell\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env          # .env is git-ignored; secrets go only there
```

**2. Run it.** Open four terminals: a local test broker, the stand-in PLC, a subscriber and the edge.

```powershell
$py = "$env:USERPROFILE\venvs\wafercell\Scripts\python.exe"
& $py tools\local_broker.py                          # terminal 1: MQTT on 127.0.0.1:1883
& $py sim\fake_plc.py --time-scale 0.2 --quiet       # terminal 2: a PLC on 127.0.0.1:5020 that runs cycles
& $py tools\mqtt_watch.py --broker local             # terminal 3: prints every event and checks for gaps
& $py edge\edge_node.py --broker local               # terminal 4: the edge
```

Expected output: the edge prints one line per event, and `mqtt_watch.py` receives each one once, in order. Here are
real lines from bench 3 (2026-12-01, times in UTC):

```
#174 22:40:47.721 cycle_start  step  1 PRODUCTIVE bench3-2026-12-01-c0010  {}
#176 22:40:47.721 wafer_start  step  1 PRODUCTIVE bench3-2026-12-01-c0010  {'yellow_level': 1}
#177 22:41:04.120 state        step  6 PRODUCTIVE bench3-2026-12-01-c0010  {'from_step': 1, 'to_step': 6, 'inferred_skipped': [2]}
#178 22:41:12.914 state        step  7 PRODUCTIVE bench3-2026-12-01-c0010  {'from_step': 6, 'to_step': 7}
#180 22:41:13.117 inspection   step  8 PRODUCTIVE bench3-2026-12-01-c0010  {'result_name': 'pass (blue)', 'result': 1}
#181 22:41:22.217 state        step 11 PRODUCTIVE bench3-2026-12-01-c0010  {'from_step': 8, 'to_step': 11}
```

Next steps, each in its own page:

| I want to… | Read |
|---|---|
| Connect Azure IoT Hub, Neon and Grafana, then run the full pipeline live | [docs/SETUP.md](docs/SETUP.md) |
| Ask the AI assistant questions about the cell (MCP) | [docs/SETUP.md, section 3](docs/SETUP.md#3-ask-the-ai-assistant-mcp) |
| Load the real bench-3 data into my own database | [docs/SETUP.md, Sample data](docs/SETUP.md#sample-data) |
| See every measured result | [docs/RESULTS.md](docs/RESULTS.md) |
| Learn how wafer images, edge AI and the delivery check work | [docs/IMAGES_AND_DELIVERY.md](docs/IMAGES_AND_DELIVERY.md) |
| Check the security, limits and earlier outage tests | [docs/SECURITY.md](docs/SECURITY.md) |
| Fix a failure seen on the bench | [docs/RUNBOOK.md](docs/RUNBOOK.md) |

## System overview

![Five-layer architecture](docs/architecture.png)

| Layer | What runs | Why this choice |
|---|---|---|
| 1 Physical | Bench 3: Micro850 PLC, Dobot M1 Pro, Elephant Robotics myCobot Pro 600, conveyor, racks, camera. For demos, the cell's own `plc_sim.py` (bench 3's PLC program) or this repo's [`sim/fake_plc.py`](sim/fake_plc.py) | Real data first. The simulators run the same register map and handshake, with stage times measured on the cell |
| 2 Network | **South:** Modbus TCP, FC01 (coils) and FC03 (registers) only, every 100 ms on the cell LAN. **North:** MQTT 3.1.1 over TLS 1.2 (8883), QoS 1, JSON (`wafercell.event.v1`), ISA-95 topic `asu/poly/rsil/wafercell/plc/events` | Modbus is what the PLC already serves. MQTT is the course's edge-to-cloud protocol: light, pub/sub, with acknowledged delivery |
| 3 Edge | Laptop PC gateway, [`edge/edge_node.py`](edge/edge_node.py) (Python) | Aggregation and local analytics ([`wafercell/derive.py`](wafercell/derive.py)), buffering (SQLite outbox, sequence number per edge, acknowledged on PUBACK), translation (Modbus → JSON), security (read-only client, schema check, TLS, device key, no inbound port), **wafer images** with **edge AI** ([`edge/image_capture.py`](edge/image_capture.py)) |
| 4 Cloud | **Azure IoT Hub** (F1, device registry + per-device auth) → [`cloud/cloud_ingest.py`](cloud/cloud_ingest.py) → **Neon PostgreSQL** ([`sql/cloud_schema.sql`](sql/cloud_schema.sql)); wafer images in a private **Azure Blob** container, uploaded through the hub | A managed hub authenticates each device. Postgres views keep every KPI definition in one auditable place. Inserts are idempotent on `(edge_id, seq)` |
| 5 Application | **Grafana Cloud** dashboard ([`tools/setup_grafana.py`](tools/setup_grafana.py)), **read-only MCP server** for an AI assistant ([`assistant/mcp_server.py`](assistant/mcp_server.py)), and the cell's own Ignition Perspective operator HMI at the bench | The dashboard is for people and the MCP server is for questions. Both use read-only database logins |

## Expected output on the real cell

![Grafana dashboard, bench 3, 2026-12-03 13:40-15:50 MST](docs/img/grafana_bench3_dec3.png)

*Grafana, real bench-3 data, 2026-12-03: 20 starts, OEE, the downtime Pareto, unconfirmed sorts and wafer-image
disagreements. Every number comes from the SQL views; Grafana only draws them.*

| Measure | Value |
|---|---|
| Starts recorded on bench 3 (3 days) | 34: 10 completed OK, 23 faulted, 1 cut off |
| Complete two-wafer cycle | 81.9-89.1 s |
| Edge → Azure IoT Hub → Neon, per event | 1.3-1.5 s |
| Events lost or duplicated in the cloud | 0 and 0 (504 events) |
| Writes sent to the PLC by the edge | 0 (checked with a packet capture) |
| Tape check on 20 real wafer images | Edge AI 20/20, cell's colour check 17/20 |
| AI assistant, 30 frozen questions | 30/30 correct, every request to act declined |

The full table with sources and the second dashboard are in [docs/RESULTS.md](docs/RESULTS.md).

## The cell this project reads (credit)

The target is **bench 3** of the ASU Polytechnic wafer-handling cell. An Allen-Bradley Micro850 PLC (192.168.10.10)
sequences a Dobot M1 Pro, an Elephant Robotics myCobot Pro 600, a conveyor carrier and an inspection camera, two wafers per START.
**The PLC program, with its Modbus register map and handshakes, and the robot bridges are the work of Alonso Preciado
Martinez. The rest of the cell (hardware setup, vision bridge, cell simulator `plc_sim.py` and operator HMI) was built
jointly by Alonso Preciado Martinez and Jatin Satyam.** None of these is part of this
repository. It adds the edge, cloud and application layers on top, by Jatin Satyam, and it never
writes to the cell: there is no new actuation path, and it is read-only by configuration. What it reads is listed in
[`docs/cell_modbus_map.md`](docs/cell_modbus_map.md).

## Repository map

```
edge/edge_node.py         edge gateway: read-only Modbus -> events -> SQLite outbox -> MQTT/TLS (Azure, EMQX or local)
edge/image_capture.py     wafer images: capture at inspection, edge AI, IoT Hub file upload to Azure Blob
wafercell/                shared code: register map (cellmap), read-only client (modbus_ro), event logic (derive)
schemas/                  JSON Schema of every event (wafercell.event.v1)
cloud/cloud_ingest.py     Azure IoT Hub (or MQTT broker) -> Neon PostgreSQL, idempotent, device-id check
sql/cloud_schema.sql      tables, views (cycles, wafers, faults, deliveries, E10 intervals, ingest status), cell.kpi() (incl. OEE)
                          and cell.fault_pareto()
grafana/                  dashboard JSON (built by tools/setup_grafana.py)
assistant/mcp_server.py   read-only MCP server (11 tools) for Claude Desktop or any MCP client
demo/run_live_demo.ps1    one command: simulator -> edge -> Azure -> Neon -> Grafana
sim/fake_plc.py           stand-in PLC (Modbus server, ground-truth log, rejects writes, injected faults and drops)
tools/                    setup_azure.ps1, setup_cloud_db.py, setup_grafana.py, set_secret.py, local_broker.py, jsonl_to_outbox.py,
                          mqtt_watch.py, rederive.py, backfill_deliveries.py, image_accuracy.py, repair_gaps.py, capture_check.py
data/bench3/              sample dataset: every event recorded on bench 3 (JSONL); 20 real wafer images with ground truth (2026-12-03)
tests/                    75 automated tests (real bench-3 replay, SQL on real data, read-only guards); CI on every push
docs/                     SETUP, RESULTS, IMAGES_AND_DELIVERY, SECURITY, VALIDATION (what is and is not tested),
                          REAL_IMAGE_ACCURACY, RUNBOOK, cell Modbus map, architecture diagram, screenshots
docs/presentation/        final slides, demo video, proposal
```

## Licence

Apache License 2.0, see [`LICENSE`](LICENSE). The cell's PLC program, bridges and simulator are not part of this repository.

