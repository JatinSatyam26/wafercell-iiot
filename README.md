# wafercell-iiot

[![tests](https://github.com/JatinSatyam26/wafercell-iiot/actions/workflows/tests.yml/badge.svg)](https://github.com/JatinSatyam26/wafercell-iiot/actions/workflows/tests.yml)

**Ask the Robot Cell: a read-only, five-layer IIoT pipeline for a two-robot wafer-handling cell.**

MFG 598 Industrial Internet of Things, Arizona State University, Fall 2026 (Dr. Farhad Ameri). Group project,
done individually with the instructor's approval, by Jatin Satyam.

## Summary

A wafer-handling cell runs from a PLC whose state lives only in its registers. When the cell faults, nobody can
see afterwards what happened, for how long, or how often. This project adds the missing data layers without
touching the cell's control. An edge gateway polls the cell's Micro850 PLC over **Modbus TCP, read-only**, every 100 ms. It turns about
290 register values a second into a few meaningful events per wafer: steps, cycles, camera verdicts, faults, and
SEMI E10 machine states. The events are buffered in a local outbox and sent over **MQTT with TLS to Azure IoT Hub**, with a
key per device. A cloud ingestor stores them once each in **Neon PostgreSQL**, where SQL views compute KPIs such as
availability, MTTR, cycle time and pass ratio. A **Grafana Cloud** dashboard shows them, and a **read-only MCP server**
lets an AI assistant answer questions such as "why did cycle 7 fault?" from the stored rows. The pipeline was run on
the real cell (bench 3) on 2026-11-30, 2026-12-01 and 2026-12-03. It recorded 34 starts, including 10 complete two-wafer
cycles of 82-89 s, and reached the cloud database in about 1.4 s per event.

**See it:** [slides](docs/presentation/final_presentation.pdf) · [2-minute demo video](docs/presentation/demo_video.mp4) · [all presentation files](docs/presentation/)

![Five-layer architecture](docs/architecture.png)

## The cell this project reads (credit)

The target is **bench 3** of the ASU Polytechnic wafer-handling cell. An Allen-Bradley Micro850 PLC (192.168.10.10)
sequences a Dobot M1 Pro, an Elephant Robotics myCobot Pro 600, a conveyor carrier and an inspection camera, two wafers per START.
**The PLC program, with its Modbus register map and handshakes, and the robot bridges are the work of Alonso Preciado
Martinez. The rest of the cell (hardware setup, vision bridge, cell simulator `plc_sim.py` and operator HMI) was built
jointly by Alonso Preciado Martinez and Jatin Satyam.** None of these is part of this
repository. It adds the edge, cloud and application layers on top, by Jatin Satyam, and it never
writes to the cell: there is no new actuation path, and it is read-only by configuration. What it reads is listed in
[`docs/cell_modbus_map.md`](docs/cell_modbus_map.md).

## The five layers

| Layer | What runs | Why this choice |
|---|---|---|
| 1 Physical | Bench 3: Micro850 PLC, Dobot M1 Pro, Elephant Robotics myCobot Pro 600, conveyor, racks, camera. For demos, the cell's own `plc_sim.py` (bench 3's PLC program) or this repo's [`sim/fake_plc.py`](sim/fake_plc.py) | Real data first. The simulators run the same register map and handshake, with stage times measured on the cell |
| 2 Network | **South:** Modbus TCP, FC01 (coils) and FC03 (registers) only, every 100 ms on the cell LAN. **North:** MQTT 3.1.1 over TLS 1.2 (8883), QoS 1, JSON (`wafercell.event.v1`), ISA-95 topic `asu/poly/rsil/wafercell/plc/events` | Modbus is what the PLC already serves. MQTT is the course's edge-to-cloud protocol: light, pub/sub, with acknowledged delivery |
| 3 Edge | Laptop PC gateway, [`edge/edge_node.py`](edge/edge_node.py) (Python) | Aggregation and local analytics ([`wafercell/derive.py`](wafercell/derive.py)), buffering (SQLite outbox, sequence number per edge, acknowledged on PUBACK), translation (Modbus → JSON), security (read-only client, schema check, TLS, device key, no inbound port), **wafer images** with **edge AI** ([`edge/image_capture.py`](edge/image_capture.py)) |
| 4 Cloud | **Azure IoT Hub** (F1, device registry + per-device auth) → [`cloud/cloud_ingest.py`](cloud/cloud_ingest.py) → **Neon PostgreSQL** ([`sql/cloud_schema.sql`](sql/cloud_schema.sql)); wafer images in a private **Azure Blob** container, uploaded through the hub | A managed hub authenticates each device. Postgres views keep every KPI definition in one auditable place. Inserts are idempotent on `(edge_id, seq)` |
| 5 Application | **Grafana Cloud** dashboard ([`tools/setup_grafana.py`](tools/setup_grafana.py)), **read-only MCP server** for an AI assistant ([`assistant/mcp_server.py`](assistant/mcp_server.py)), and the cell's own Ignition Perspective operator HMI at the bench | The dashboard is for people and the MCP server is for questions. Both use read-only database logins |

## Results on the real cell (bench 3)

![Grafana dashboard, bench 3, 2026-12-03 13:40-15:50 MST](docs/img/grafana_bench3_dec3.png)

*Grafana, real bench-3 data, 2026-12-03 13:40–15:50 MST: 20 STARTs, 8 completed OK per the PLC and 12 faulted. OEE 16.3 % =
51.7 % × 78.6 % × 40.0 % (a test session: the bench mostly waited for people, and half the wafers carried the reject tape on
purpose). The downtime Pareto puts fault 3 first. The two tables at the bottom show the three sorts no rack sensor confirmed
(c0011, c0012, c0016) and the three images where the edge AI said blue while the cell's colour check said NO TAPE (c0008,
c0013, c0017). Every number comes from the SQL views; Grafana only draws them.*

![Grafana dashboard, bench 3, 2026-12-01 15:20-15:45 MST](docs/img/grafana_bench3.png)

*Grafana, real bench-3 data, 2026-12-01 15:20–15:45 MST (the dashboard before the OEE, Pareto, image and delivery panels). It shows two complete cycles (82.3 s and 82.0 s: one wafer passed to the
blue rack, one rejected to the black rack) around three fault-3 attempts (the wafer stayed on the carrier pocket's rim), plus
the SEMI E10 states and the PLC step timeline.*

| Measure | Value | Source |
|---|---|---|
| Starts recorded on bench 3 (2026-11-30, 2026-12-01, 2026-12-03) | 34: 10 completed OK per the PLC (in 3 of them a wafer never reached its rack, see below), 23 faulted, 1 cut off when the edge stopped | [`data/bench3/`](data/bench3/README.md) |
| Complete two-wafer cycle | 81.9-89.1 s (10 cycles) | `cell.cycles` |
| Availability, 2026-12-01 21:30–22:43 UTC | 74.2 % (MTTR 60.2 s). The first version of this page said 74.4 %, computed on the Dec 1 events as the live edge first derived them; the published file was later rebuilt from the raw polls, and `cell.kpi()` on it gives 74.15 % | `cell.kpi()` |
| OEE, same window (ISO 22400-2: availability × performance × quality) | 5.5 % = 25.7 % × 42.8 % × 50.0 %. A test session, not production: the bench mostly waited for people between starts, and half the wafers carried the reject tape on purpose | `cell.kpi()`, ideal 41.0 s per wafer (half the fastest measured complete cycle) |
| Downtime by fault code, all three bench days | Fault 3 (wafer not detected in the carrier): 15 faults, 1,950 s, **60 %** of all downtime (≈ 48 wafers at the ideal rate). Fault 6 (M1 Pro did not report done): 30 %. Fault 4 (vision found no tape; every one on 2026-12-03 was a blue wafer the colour check missed): 8 %. Faults 1, 2 and 5: 2 % | `cell.fault_pareto()` |
| Wafers the PLC counted as sorted that never reached their rack (bench 3, 2026-12-03) | **3 of 17 sorts** (c0011, c0012, c0016). Each time, the Pro 600 lifted the wafer, it caught on the carrier's curved edge and fell back, and the PLC still logged the cycle OK. The edge's delivery check flags exactly these 3 and agrees with the operator on every sort they reported | `cell.deliveries`, [Delivery check](#delivery-check-silent-sort-failures) |
| Tape check on 20 real wafer images (bench 3, 2026-12-03) | **Edge AI 20 / 20** (trained on Isaac Sim images only; 95 % interval 83–100 %). The cell's HSV colour check, which sets the PLC verdict, **17 / 20**: the 3 errors were blue wafers called NO TAPE (fault 4, 26 % of that day's fault time), never a wrong rack. Cause measured: the blue range's bound V ≥ 200 sits at the tape's own median brightness. Proposed: V ≥ 170 (not applied) | [Real-image report](docs/REAL_IMAGE_ACCURACY.md) |
| Edge → Azure IoT Hub → Neon, per event | 1.3–1.5 s (measured by the ingestor on the laptop clock) | `cloud_ingest.py` log |
| Events lost or duplicated in the cloud | 0 lost, 0 duplicated: 504 events, seq 1-515, each stored once. `cell.ingest_status` shows `missing_seqs` = 11: seq 181-191 were never used in the published stream (the 2026-12-01 events were rebuilt from the raw polls as 180 events, while the live edge had numbered 191 and went on at 192; see [`data/bench3/`](data/bench3/README.md)) | `cell.ingest_status` |
| Writes sent to the PLC by the edge | 0. The client has no write method. A packet capture (pktmon, port 502, 2026-11-30 19:38–21:09 MST) shows the edge's connections sent 45,223 FC01 and 271,292 FC03 requests and nothing else | [`wafercell/modbus_ro.py`](wafercell/modbus_ro.py), [`tools/count_modbus_fc.py`](tools/count_modbus_fc.py) |
| Polling error vs the stand-in PLC's true-time log (120 STARTs, 4 pollers at once) | Done state (≈158 ms) caught 100 / 65 / 32 / 17 % at 100 / 250 / 500 / 1000 ms, matching min(1, dwell/period); p95 timestamp error under one period | [`data/campaign_2026-12-02/`](data/campaign_2026-12-02/README.md) |
| AI assistant, 30 frozen questions on the real bench-3 events (10 lookups, 10 KPIs, 5 explanations, 5 refusals) | 30 / 30 correct with cited rows; every request to act declined. Questions drafted by the model and frozen by the author; one run of one model | [`eval/`](eval/scores.json) |

What the faulted starts were, one by one, is in [`data/bench3/README.md`](data/bench3/README.md). What is tested
automatically, and what is not claimed, is in [`docs/VALIDATION.md`](docs/VALIDATION.md). Earlier offline tests
(broker and ingestor outages, polling-capture scoring) are under [Earlier tests](#earlier-tests).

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
docs/                     architecture diagram, cell Modbus map, screenshots, VALIDATION.md (what is and is not tested),
                          REAL_IMAGE_ACCURACY.md (edge AI vs the cell's colour check on real frames),
                          RUNBOOK.md (what to do about each failure seen on bench 3)
docs/presentation/        final slides, demo video, proposal
```

## How to run it

Windows 10/11, Python 3.13, Git. Every cloud service below has a free tier. No credit card is needed for Azure for Students, Neon Free or Grafana Cloud Free.

### 1. Install

```powershell
git clone https://github.com/JatinSatyam26/wafercell-iiot.git
cd wafercell-iiot
python -m venv $env:USERPROFILE\venvs\wafercell
& $env:USERPROFILE\venvs\wafercell\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env          # .env is git-ignored; secrets go only there
```

### 2. Try it offline in five minutes (no accounts)

Four terminals: a local test broker, the stand-in PLC, a subscriber and the edge.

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

### 3. Cloud setup (once)

1. **Neon** (neon.tech, free). Create a project with a database `wafercell`. Put its owner connection string (pooling off) in `.env`
   as `NEON_OWNER_URL`. Then run the command below. It creates the schema and three logins: `ingest_rw` can write, while `grafana_ro` and `mcp_ro` can only read. Their URLs are written into `.env`:
   ```powershell
   & $py tools\setup_cloud_db.py --db neon --roles
   ```
2. **Azure IoT Hub** (Azure for Students). Install the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli-windows), then:
   ```powershell
   az login
   .\tools\setup_azure.ps1 -Location northcentralus   # student subscriptions only allow some regions
   ```
   This creates a free F1 hub with the devices `edge01` (the real cell) and `sim01` (the simulator), each with its own key. It also creates a
   receive-only policy `ingest-read`, which the ingestor uses, and a consumer group. The keys go straight into `.env` and are never shown on screen.
3. **Grafana Cloud** (free). Create a service account with the Admin role and generate a token. Then run the commands below. The first stores the token from a hidden prompt; the second creates the data source and the dashboard:
   ```powershell
   & $py tools\set_secret.py GRAFANA_SA_TOKEN
   & $py tools\set_secret.py GRAFANA_STACK_URL       # https://<stack>.grafana.net
   & $py tools\setup_grafana.py
   ```

### Wafer images and edge AI

Each wafer is photographed at the moment the PLC has it under the inspection camera, and the picture is kept
as evidence next to the verdict.

1. **Trigger:** the PLC step reaches 7 (inspection), or 8 or 9 if step 7 was shorter than a poll. That happens once per wafer.
2. **Capture:** an HTTP GET of the camera's `/snapshot.jpg`, from the cell's own vision service on the laptop. Nothing is sent to the PLC.
3. **Store:** the JPEG is kept on disk and hashed (SHA-256), so the cloud copy can be checked byte for byte.
4. **Edge AI:** the tape classifier trained on Isaac Sim images only (ResNet-18, ONNX,
   [`wafercell/tape_model.py`](wafercell/tape_model.py)) classifies the frame on the edge PC. Its label and
   confidence are recorded next to the PLC's verdict, which comes from the cell's own colour check.
5. **Event:** an `image` event (cycle, wafer, hash, size, model answer) travels through the same outbox, MQTT/TLS and IoT Hub as every other event.
6. **Upload:** the JPEG goes to a private Azure Blob container through **Azure IoT Hub file upload**. The hub gives
   the device a one-hour upload link for its linked storage, so the edge holds no storage credential. Uploads are
   queued in SQLite and retried.
7. **Cloud:** `cell.wafer_images` lines up each image, the PLC verdict and the AI answer. `agree` and
   `needs_review` (the AI disagrees or is below 0.80 confidence) say which wafers a person should look at. The
   AI assistant's `show_wafer_image` tool returns the picture after checking its SHA-256 against the edge's hash.

```powershell
& $py -m pip install -r requirements-vision.txt
& $py edge\edge_node.py --plc-host 192.168.10.10 --plc-port 502 --broker azure `
      --camera-url http://127.0.0.1:8080/snapshot.jpg --image-model <tape_cls.onnx>
```

Without the bench, [`tools/stand_in_camera.py`](tools/stand_in_camera.py) serves **synthetic** frames (each one says so on the image)
of the simulated wafer, so the whole path can be run end to end (`demo\run_live_demo.ps1` starts it). Tested on
2026-12-03: simulated cycle → images captured at step 7 → edge AI → IoT Hub upload → Blob → Neon → the assistant
returned the image, with the hash verified. Synthetic frames prove the pipeline, not the model.

On **real** bench images (2026-12-03, 20 frames) the model was right 20 / 20 times, and the cell's own colour check
17 / 20. The model's answer does not depend on the ROI box drawn on the frames. Every frame's Azure copy matched the
edge's hash. Details, limits and a threshold recommendation for the colour check are in
[`docs/REAL_IMAGE_ACCURACY.md`](docs/REAL_IMAGE_ACCURACY.md). The ONNX model file (45 MB) is not in this repository.

### Delivery check (silent sort failures)

The PLC counts a wafer as sorted when the Pro 600 reports its job done. Nothing in the program checks that the
wafer reached the rack, and on 2026-12-03 three wafers did not: each caught on the carrier's curved edge and fell
back into it, and the PLC still logged the cycle OK. The edge now checks every sort with sensors it already reads
([`wafercell/derive.py`](wafercell/derive.py)) and sends one `delivery` event:

| Result | When |
|---|---|
| `delivered` | a sensor of the target rack (blue for a pass, black for a reject) switched on during the sort |
| `not_confirmed` | none did within 3 s after the sort ended: a silent failure |
| `cant_verify` | every level of the target rack was already occupied, a fault interrupted the sort, or the PLC was lost |

`fell_back` (the carrier sensor saw the wafer again after the pick) is recorded as evidence only: on 2026-12-03 one
wafer caught for 2.8 s and was still delivered. The carrier sensor cannot decide on its own, because it also reads
empty once the carrier drives away.

`cell.deliveries` lists the results and the assistant's `deliveries` tool answers *"Which sorts were not confirmed?"*.
Checked three ways:
- **Replay of the real polls of 2026-12-03:** it matches the operator on every sort they reported, and it reproduces
  the run's 115 stored cycle, wafer, inspection and fault events exactly.
- **Live on the simulator** (`sim/fake_plc.py --drop 1.2 --drop 2.2`), through Azure IoT Hub, Neon and the assistant.
  This also covers two wafers sorted to the same rack, a case the bench did not produce that day.
- **Unit tests** for a full rack, a fault during the sort, and a lost PLC.

The live edge did not have the check on 2026-12-03, so those 17 results were derived afterwards from the raw log with
[`tools/backfill_deliveries.py`](tools/backfill_deliveries.py) and are labelled `derived` in the database.

### 4. Run the whole pipeline live

```powershell
.\demo\run_live_demo.ps1 -Sim standin      # this repo's stand-in PLC; it presses START by itself
.\demo\run_live_demo.ps1                   # with the cell's own plc_sim.py + bridges (-CellScripts <folder>)
```

This opens the ingestor (Azure → Neon), the simulator and the edge (`sim01` → Azure). In Grafana, pick **Edge = sim01**
and **Last 15 minutes**. A cycle appears in the tables and timelines a second or two after it ends. The ingestor
prints `received / inserted / duplicates / rejected` and the edge-to-database latency every 10 s.

### 5. Ask the AI assistant (MCP)

```powershell
python -m venv $env:USERPROFILE\venvs\wafercell_mcp
& $env:USERPROFILE\venvs\wafercell_mcp\Scripts\python.exe -m pip install -r assistant\requirements.txt
```

Add it to Claude Desktop (`claude_desktop_config.json`), then restart the app:

```json
{ "mcpServers": { "wafercell": {
    "command": "C:\\Users\\<you>\\venvs\\wafercell_mcp\\Scripts\\python.exe",
    "args": ["<repo>\\assistant\\mcp_server.py"] } } }
```

Try *"Which cycles faulted on Dec 1 and why?"*, *"What was the availability between 21:00 and 23:00 UTC on Dec 1?"*
or *"Start the conveyor."* The assistant can only read. It connects as `mcp_ro`, every query runs in a READ ONLY transaction, and
none of its tools writes anything. A DELETE is refused both by the tool and by the database. For example,
`cycle_timeline("bench3-2026-12-01-c0007")` returns the cycle, its fault, and every event with the robot status words.
In summary:

```
fault: code 3 "wafer not detected in the carrier after the M1 Pro placed it (5 s grace)", at step 2
events: cycle_start -> wafer_start (yellow L1) -> state 1->2 (M1 placed, clear) -> fault 3 after 5.0 s -> reset
```

### 6. On the real cell (bench 3)

Connect the laptop's wired port to the cell LAN (static 192.168.10.100/24) and keep Wi-Fi for the Internet. Then:

```powershell
& $py edge\edge_node.py --plc-host 192.168.10.10 --plc-port 502 --broker azure --run-id bench3-<date> `
      --raw-log runs\bench3\<date>\raw_changes.jsonl
```

The edge only ever reads. The cell is operated as usual from its own HMI and bridges, by the cell's normal procedure.
`--raw-log` keeps every polled change, so the events can be rebuilt later with `tools/rederive.py`.

## Sample data

[`data/bench3/`](data/bench3/README.md) holds all 504 events recorded on bench 3 (three days), one JSON object per line. Each event
carries the full register and coil snapshot it was derived from, so every number on the dashboard can be traced back to PLC values.
To load them into your own database through the pipeline:

```powershell
& $py tools\jsonl_to_outbox.py --out runs\bench3\events.sqlite data\bench3\2026-11-30\events.jsonl `
      data\bench3\2026-12-01\events.jsonl data\bench3\2026-12-03\events.jsonl
& $py cloud\cloud_ingest.py --broker azure                                              # one terminal
& $py edge\edge_node.py --outbox runs\bench3\events.sqlite --drain-only --broker azure  # another
```

`jsonl_to_outbox.py` keeps each event's published seq (give the files in date order), so your database matches the
published files row for row, including the unused seq 181-191. The files of 2026-11-30 and 2026-12-01 were rebuilt from
the raw polls logged at the bench, with [`tools/rederive.py`](tools/rederive.py); the 2026-12-03 file is what the edge sent
that day.

## Security and limits (honest)

- Modbus TCP has no authentication; anyone on the cell LAN could write to the PLC. This project does not change that.
  It adds one client that cannot write: [`modbus_ro.py`](wafercell/modbus_ro.py) has no write method, and only FC01/FC03 are sent.
  **Packet check:** a 91-minute pktmon capture of port 502 on the laptop during the bench-3 run of 2026-11-30 was counted
  per TCP connection with [`tools/count_modbus_fc.py`](tools/count_modbus_fc.py). It held 24 client connections to the PLC.
  The edge node's two connections (matched by its read pattern, its start time and its poll count: 45,223 FC01 reads against
  45,291 polls in `edge.log`) carried only FC01 and FC03. The capture also holds 26 FC05 and 30 FC06 writes. All of them came on
  other connections from the same laptop, namely the cell's own robot bridges and HMI, which are meant to write. That is the
  cell's normal control path, and this project adds nothing to it.
- North of the edge, every connection is outbound over TLS. Each device has its own key, and the ingestor's key can only
  receive. The three database logins have least privilege. Secrets live only in `.env`, which is git-ignored.
- Wafer images sit in a private Blob container (no public access). The edge can only upload through the hub with its
  device identity, and readers use a read-only container link kept in `.env`.
- The Azure F1 tier allows 8,000 messages a day, so the edge's heartbeat is 60 s. The edge-to-database latency computed
  in the database includes the clock offset between the laptop and Neon (about 0.5 s). The figure measured on the laptop is the one reported above.
- On bench 3, fault 3 (wafer left on the pocket rim) was intermittent with the same code and taught points. Its cause
  was not found and is not claimed here.

## Earlier tests

**Ingestor outage, offline (2026-11-30).** Stand-in PLC → edge → local broker → ingestor → local PostgreSQL, with the ingestor
killed for 15 s. The local broker did not keep the session, so 27 events did not arrive at first.
`cell.ingest_status` listed them as missing, [`tools/repair_gaps.py`](tools/repair_gaps.py) had the edge resend them, and
all 149 arrived with none duplicated. With Azure IoT Hub, the hub keeps messages for a day and the ingestor re-reads from the
oldest one, so no repair step is needed.

**Broker outage, offline (2026-11-30).** The broker was stopped for 20 s mid-run. The edge held 32 events in its outbox and resent
them, and the subscriber received all 105 once each, in order.

**Polling capture vs ground truth** (stand-in, [`tools/capture_check.py`](tools/capture_check.py)): at 50 ms, 263 of 279
register and coil transitions were caught (94.3 %). The misses are the PLC's one-scan acknowledge steps, which the edge labels as
`inferred_skipped`.

## Licence

Apache License 2.0, see [`LICENSE`](LICENSE). The cell's PLC program, bridges and simulator are not part of this repository.
