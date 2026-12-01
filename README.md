# wafercell-iiot

**Ask the Robot Cell:** a five-layer IIoT prototype that reads a two-robot wafer-handling cell's PLC over
Modbus TCP, read-only, sends state-change events to the cloud over MQTT v5 with TLS, stores them in a cloud
PostgreSQL database with KPI views, and shows them on a dashboard and to a read-only AI assistant.

MFG 598 (Industrial Internet of Things, ASU, Fall 2026) group project, done individually with the
instructor's approval.

## The cell this project reads (credit)

The target is **bench 3** of the ASU Polytechnic wafer-handling cell, the bench set up for this course: an
Allen-Bradley Micro850 PLC sequences a Dobot M1 Pro SCARA, an Elephant myCobot Pro 600, a conveyor carrier, a
laser gantry and an inspection camera, two wafers per START. The PLC program, the Modbus register map and the
robot, laser and vision bridge scripts are the work of **Alonso Preciado Martinez** and the cell team.
This repository does not contain or claim them. It adds the supervisory, data and application layers on top,
and it **never writes to the cell**: no new actuation path, read-only by configuration.

What this project reads from the PLC: [`docs/cell_modbus_map.md`](docs/cell_modbus_map.md).

## Status

| Part | State |
|---|---|
| `sim/fake_plc.py` v2: protocol-accurate stand-in PLC + ground-truth log (bench-1 handshake) | done, tested 2026-10-05 |
| `tools/capture_check.py`: read-only poller + scorer against the ground truth | done, tested 2026-10-05 |
| Stand-in PLC updated to the cell's full register map (step mirror, fault codes, sensors, counters) + replay of recorded cell logs | in progress |
| Edge node: Modbus -> events -> store-and-forward outbox -> MQTT v5/TLS | in progress |
| Cloud: managed MQTT broker, ingestor, PostgreSQL schema and KPI views | planned |
| Application: dashboard, operator HMI, read-only MCP server | planned |

## Quick start (Windows, the parts that exist today)

```powershell
python -m venv $env:USERPROFILE\venvs\wafercell
& $env:USERPROFILE\venvs\wafercell\Scripts\python.exe -m pip install -r requirements.txt
.\run_fake_plc.ps1 -Cycles 10 -FaultEvery 5
```

In a second terminal, poll it read-only and score the capture:

```powershell
& $env:USERPROFILE\venvs\wafercell\Scripts\python.exe tools\capture_check.py --poll-ms 250 --truth runs\<run-id>\truth.jsonl
```

## fake_plc.py v2

A Modbus TCP server that behaves like the cell's PLC, so everything above it can be built and measured with
the cell switched off.

- **Ground-truth log** `runs/<run-id>/truth.jsonl`: one JSON line per register/coil change, step change,
  cycle start/end and fault, with `ts_utc`, `t_ns` (epoch ns) and `mono_ns`, taken the instant the value
  became visible to Modbus readers.
- **Writes rejected and logged** (`write_attempt` records) unless `--allow-writes`.
- **Load records** every `--load-interval` s: Modbus requests served per function code.
- `--bridge-latency` sets how long the short `done` state is visible; `--time-scale` speeds up motion times
  without changing the handshake dwells; `--fault-every N`.
- Binds to `127.0.0.1:5020` by default, so it can never appear on the cell LAN.
- Uses the pymodbus 3.15 API (`SimDevice` with an access action).

## Pilot result (`runs/examples/test-v2-054240`)

6 accelerated cycles (`--time-scale 0.05`), one injected M1 Pro fault, two pollers at once:

| Poll period | Transitions captured | `done` (status 2) captured | median timestamp error |
|---|---|---|---|
| 10 ms | 73 / 73 (100%) | 9 / 9 | 2–8 ms |
| 250 ms | 66 / 70 (94.3%) | 5 / 9 | 75–170 ms |

The `done` state lasts about 150 ms, so a 250 ms poller misses it roughly 40% of the time: the polling
error the project measures.

## Licence

Apache License 2.0, see [`LICENSE`](LICENSE).
