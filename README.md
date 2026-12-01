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
| `sim/fake_plc.py` v3: stand-in PLC with the cell's full register map, sequencer and replay modes, ground-truth log | done, tested 2026-11-30 |
| `tools/capture_check.py`: read-only poller + scorer against the ground truth | done, reads the full map |
| Edge node: Modbus -> events -> store-and-forward outbox -> MQTT v5/TLS | next |
| Cloud: managed MQTT broker, ingestor, PostgreSQL schema and KPI views | planned |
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
  START and resets faults. Bench stage times by default (about 145 s per two-wafer run); `--time-scale` shrinks
  the motions for long runs. Faults on demand: `--fault CODE@CYCLE[.WAFER]` (1 bridge 99, 2 rack empty,
  3 wafer not in carrier, 4 no tape, 5 carrier did not return) or `--fault-every N`. As on the bench, the
  acknowledge steps 2, 5 and 10 last only one or two PLC scans (`--ack`, 10 ms).
- **Replay:** `--replay CSV [CSV ...] --speed X` plays back cell logs recorded on the real bench (one row a second
  plus one per step change) through the same registers.

Both modes write a **ground-truth log** `runs/<run-id>/truth.jsonl` (every register/coil change with the UTC instant
it became visible to Modbus readers, plus cycle, wafer, fault and operator records), **reject and log every
Modbus write** (`write_attempt`; `--allow-writes` to accept), count the Modbus requests served per function code,
and bind to `127.0.0.1:5020` so they can never appear on the cell LAN.

## Results so far

**Stand-in, 5 cycles at `--time-scale 0.05` with faults 3, 4 and 1 injected, polled every 50 ms**
(`runs/examples/test-v3-sim`): 263 of 279 register/coil transitions captured (94.3%); the misses are the
one-scan acknowledge steps (step 1->2 caught 3 of 7 times, step 11->12 never). The one write attempted during
the run was rejected and logged.

**The same effect in the bench's own data.** The cell's logger, polling at 50 ms, recorded step jumps 1->3,
4->6 and 8->11 throughout the 2026-11-04 session: it never saw steps 2, 5 and 10. On the real cell these steps
are shorter than a 50 ms poll.

**Pilot with the September stand-in** (`runs/examples/test-v2-054240`, 6 accelerated cycles, two pollers):

| Poll period | Transitions captured | `done` (status 2) captured | median timestamp error |
|---|---|---|---|
| 10 ms | 73 / 73 (100%) | 9 / 9 | 2–8 ms |
| 250 ms | 66 / 70 (94.3%) | 5 / 9 | 75–170 ms |

## Licence

Apache License 2.0, see [`LICENSE`](LICENSE).
