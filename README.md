# wafercell-iiot

**Ask the Robot Cell:** a five-layer IIoT prototype that reads a two-robot wafer-handling cell's PLC over
Modbus TCP, read-only, sends state-change events to the cloud over MQTT v5 with TLS, stores them in a cloud
PostgreSQL database with KPI views, and shows them on a dashboard and to a read-only AI assistant.

MFG 598 (Industrial Internet of Things, ASU, Fall 2026) group project, done individually with the
instructor's approval.

## The cell this project reads (credit)

The target is **bench 3** of the ASU Polytechnic wafer-handling cell, the bench set up for this course: an
Allen-Bradley Micro850 PLC (192.168.10.10) sequences a Dobot M1 Pro SCARA, an Elephant myCobot Pro 600, a
conveyor carrier and an inspection camera, two wafers per START; unlike the original bench it has no laser gantry.
The PLC program, the Modbus register map and the robot and vision bridge scripts are the work of
**Alonso Preciado Martinez** and the cell team.
This repository does not contain or claim them. It adds the supervisory, data and application layers on top,
and it **never writes to the cell**: no new actuation path, read-only by configuration.

What this project reads from the PLC: [`docs/cell_modbus_map.md`](docs/cell_modbus_map.md).

## Status

| Part | State |
|---|---|
| `sim/fake_plc.py` v3: stand-in PLC with the cell's full register map, sequencer and replay modes, ground-truth log | done, tested 2026-11-30 |
| `tools/capture_check.py`: read-only poller + scorer against the ground truth | done, reads the full map |
| `edge/edge_node.py`: read-only Modbus -> events -> SQLite outbox -> MQTT (QoS 1, TLS) | done, tested offline 2026-11-30; EMQX (MQTT 5/TLS) test pending the account |
| `cloud/cloud_ingest.py` + `sql/cloud_schema.sql`: MQTT -> PostgreSQL, views and `cell.kpi()` | done, tested offline 2026-11-30; Neon/EMQX run pending the accounts |
| Application: dashboard, operator HMI, read-only MCP server | planned |

## Quick start (Windows)

```powershell
python -m venv $env:USERPROFILE\venvs\wafercell
& $env:USERPROFILE\venvs\wafercell\Scripts\python.exe -m pip install -r requirements.txt
.\run_fake_plc.ps1                                # the cell's program at bench speed, forever
.\run_fake_plc.ps1 -Cycles 10 -FaultEvery 3 -TimeScale 0.2
```

In a second terminal, poll it read-only and score what the poller caught:

```powershell
& $env:USERPROFILE\venvs\wafercell\Scripts\python.exe tools\capture_check.py --poll-ms 250 --truth runs\<run-id>\truth.jsonl
```

## The stand-in PLC (`sim/fake_plc.py` v3)

A Modbus TCP server that looks register for register like the cell's Micro850
([`docs/cell_modbus_map.md`](docs/cell_modbus_map.md), shared in code as [`wafercell/cellmap.py`](wafercell/cellmap.py)),
so everything above it can be built and measured with the cell switched off. Two modes:

- **Sequencer:** the cell's PLC program (two wafers per START: M1 Pro pick, laser, camera, Pro 600 sort to the
  blue or black rack, carrier return, conveyor homing after power-on) with the bridges' handshake (status
  0 / 1 / 2 / 99), the rack, carrier and vacuum sensors, pass/reject counters and an operator who restocks, presses
  START and resets faults. Stage times default to the values the cell team measured on bench 1, which runs the
  same PLC program (about 145 s per two-wafer run); `--time-scale` shrinks
  the motions for long runs. Faults on demand: `--fault CODE@CYCLE[.WAFER]` (1 bridge 99, 2 rack empty,
  3 wafer not in carrier, 4 no tape, 5 carrier did not return) or `--fault-every N`. As on the bench, the
  acknowledge steps 2, 5 and 10 last only one or two PLC scans (`--ack`, 10 ms).
- **Replay:** `--replay CSV [CSV ...] --speed X` plays back a log written by the cell's own logger (`Run_logger`
  CSV: one row a second plus one per step change) through the same registers. No such log is included here;
  logs of bench 3 recorded by this project's edge will be added under `data/` with their date and source.

Both modes write a **ground-truth log** `runs/<run-id>/truth.jsonl` (every register/coil change with the UTC instant
it became visible to Modbus readers, plus cycle, wafer, fault and operator records), **reject and log every
Modbus write** (`write_attempt`; `--allow-writes` to accept), count the Modbus requests served per function code,
and bind to `127.0.0.1:5020` so they can never appear on the cell LAN.

## The edge node (`edge/edge_node.py`)

```
PLC (read-only FC01/FC03, every 100 ms) -> derive events -> SQLite outbox (seq) -> MQTT QoS 1 -> broker
```

- **Poll**: one FC03 read (holding registers 0-52) and one FC01 read (coils 0-16) per period, through
  [`wafercell/modbus_ro.py`](wafercell/modbus_ro.py), which has no write method.
- **Derive** ([`wafercell/derive.py`](wafercell/derive.py)): about 280 values a second become a few events per
  wafer: `state` (step change), `cycle_start` / `cycle_end` (one START, two wafers), `wafer_start`, `inspection`
  (the camera's verdict), `fault` / `fault_cleared`, `source_lost` / `source_restored`, each with a SEMI E10-style
  state (PRODUCTIVE, STANDBY, UNSCHEDULED_DOWN, UNKNOWN) and the full register/coil snapshot it came from. Steps
  shorter than the poll (the one-scan acknowledge steps) are listed as `inferred_skipped` from the program's step
  order, labelled as inferred.
- **Outbox**: every event is validated against [`schemas/wafercell.event.v1.json`](schemas/wafercell.event.v1.json),
  numbered and written to SQLite **before** it is sent; a row is marked sent only when the broker's PUBACK arrives.
  `(edge_id, seq)` never repeats, so the cloud can store idempotently.
- **Publish**: ISA-95 topic tree `asu/poly/rsil/wafercell/...`: `plc/events` (QoS 1), `plc/state` (retained
  snapshot), `edge01/status` (retained heartbeat, Last Will). At most 8 messages a second and a hard hourly kill
  switch, so a bug cannot exhaust the free broker quota; throttled events wait in the outbox.

Try the whole chain offline (four terminals; `tools/local_broker.py` is a local MQTT 3.1.1 test broker, the project's
real broker is EMQX Cloud over MQTT 5 and TLS):

```powershell
$py = "$env:USERPROFILE\venvs\wafercell\Scripts\python.exe"
& $py tools\local_broker.py
& $py sim\fake_plc.py --time-scale 0.1 --quiet
& $py tools\mqtt_watch.py --broker local
& $py edge\edge_node.py --broker local
```

## The cloud side (`cloud/cloud_ingest.py`, `sql/cloud_schema.sql`)

```
broker (persistent session) -> cloud_ingest.py -> cell.events (unique edge_id, seq) -> views + cell.kpi()
```

- **Ingestor**: subscribes with a persistent session, writes each batch in one transaction with
  `ON CONFLICT (edge_id, seq) DO NOTHING`, and sends the broker's acknowledgement only **after** the commit, so a
  crash between broker and database makes the broker deliver again instead of losing the event. Bad JSON or
  schema failures go to `cell.ingest_rejects`. The database link closes when idle so Neon can scale to zero.
- **Database** (one table, the rest are views): `cell.cycles`, `cell.wafers`, `cell.faults`, `cell.e10_intervals`,
  `cell.ingest_status` (missing sequence numbers, edge-to-database latency), `cell.latest_state`, and
  `cell.kpi(from, to)`: availability, utilization, MTBF, MTTR, mean cycle time, throughput and pass ratio, defined
  in the SQL file after ISO 22400-2 as far as Modbus shows the cell.
- **Setup**: `tools/setup_cloud_db.py --db neon --roles` creates the schema and three least-privilege logins
  (`ingest_rw` writes; `grafana_ro` and `mcp_ro` can only read) and writes their URLs into `.env`.
- **Repair**: `tools/repair_gaps.py` lists sequence numbers the database is missing and marks them unsent in the
  edge's outbox; the running edge resends them and duplicates are ignored.

## Results so far

**Ingestor crash, offline test (2026-11-30).** Stand-in PLC -> edge -> local broker -> ingestor -> local
PostgreSQL, ingestor killed for 15 s mid-run. The local test broker did not keep the ingestor's session, so 27
events (seq 29-55) did not reach the database; `cell.ingest_status` reported them as missing. `repair_gaps.py`
marked them unsent, the edge resent them, and the database ended with all 149 events, none missing; median
edge-to-database latency 0.55 s (p95 33 s, the events that waited out the crash). On EMQX the persistent session
should cover this case without a repair; that is the next test.


**Edge to broker, offline test (2026-11-30).** Stand-in PLC at `--time-scale 0.05`, edge polling every 100 ms,
local broker stopped for 20 s mid-run: the edge kept polling and held 32 events in the outbox, resent them when the
broker returned, and the subscriber received all 105 events once each, in order, with no gaps (`mqtt_watch.py`
delivery check). A PLC outage of 5 s produced `source_lost` / `source_restored` events with the cell's state
UNKNOWN in between.


**Stand-in, 5 cycles at `--time-scale 0.05` with faults 3, 4 and 1 injected, polled every 50 ms**
(`runs/examples/test-v3-sim`): 263 of 279 register/coil transitions captured (94.3%); the misses are the
one-scan acknowledge steps (step 1->2 caught 3 of 7 times, step 11->12 never). The one write attempted during
the run was rejected and logged.

**Pilot with the September stand-in** (`runs/examples/test-v2-054240`, 6 accelerated cycles, two pollers):

| Poll period | Transitions captured | `done` (status 2) captured | median timestamp error |
|---|---|---|---|
| 10 ms | 73 / 73 (100%) | 9 / 9 | 2–8 ms |
| 250 ms | 66 / 70 (94.3%) | 5 / 9 | 75–170 ms |

## Licence

Apache License 2.0, see [`LICENSE`](LICENSE).
