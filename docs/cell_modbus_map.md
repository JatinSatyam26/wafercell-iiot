# What this project reads from the cell's PLC

The cell's Micro850 program, its Modbus register map and the robot, laser and vision bridges are the work of
**Alonso Preciado Martinez** and the cell team. This page only writes down what the read-only edge decodes; the PLC
program and the bridges are not in this repository.

**Target bench:** bench 3, the bench set up for this course (MFG 598, Prof. Farhad Ameri). It runs the original
bench's PLC program and bridge protocol (a forward run of two wafers per START) **without the laser gantry**.
Addresses as found on its switch (2026-11-30):

| Device | Address |
|---|---|
| Micro850 PLC (Modbus TCP server, port 502) | 192.168.10.10 |
| myCobot Pro 600 | 192.168.10.20 |
| Dobot M1 Pro | 192.168.10.40 |
| edge laptop (wired, static, no gateway) | 192.168.10.100 |

The robots' taught points are fixed on this bench and are never touched; they are not on Modbus anyway.
The edge uses **only** function codes 01 (Read Coils) and 03 (Read Holding Registers).

**What bench 3's PLC maps** (checked 2026-11-30 with single read-only requests): holding registers 0-1, 10-11, 30,
40 and 50-52, and coils 1-17. Registers 20/21 (the laser handshake) are **not mapped**: there is no laser gantry, and
a read there returns Modbus exception 2 (illegal data address). Reads that span an unmapped address fail too, so the
edge reads the map in groups (`wafercell/modbus_ro.py`) and leaves the laser out on this bench.

## Holding registers (protocol address = 4xxxxx - 400001)

| Address | CCW | Name | Meaning |
|---|---|---|---|
| 0 | 400001 | Cmd_Word | Pro 600 job: 1 place in BLUE rack (pass), 4 place in BLACK rack (reject), 2 home |
| 1 | 400002 | Status_Word | Pro 600 status: 0 idle, 1 busy, 2 done, 99 fault |
| 10 | 400011 | Cmd_Word_2 | M1 Pro job: 1 pick yellow level 1, 3 pick yellow level 2 (pick AND place in the carrier), 2 home |
| 11 | 400012 | Status_Word_2 | M1 Pro status, same codes |
| 20 | 400021 | Cmd_Word_3 | laser job: 1 trace the marking pattern, 2 home (benches with a laser gantry; **not mapped on bench 3**) |
| 21 | 400022 | Status_Word_3 | laser status, same codes (**not mapped on bench 3**) |
| 30 | 400031 | Step_Mirror | sequencer step (table below) |
| 40 | 400041 | Vision_Result | 0 cleared, 1 pass (blue tape), 2 reject (green tape), 3 no tape |
| 50 | 400051 | Fault_Code | table below |
| 51 | 400052 | Pass_Count | wafers sent to the blue rack |
| 52 | 400053 | Reject_Count | wafers sent to the black rack |

## Sequencer steps (Step_Mirror)

| Step | What happens | Ends when |
|---|---|---|
| 0 | idle | START with E-stop OK -> 1 (or 90 first if the conveyor is not homed) |
| 90 | conveyor homes to the datum switch | home done |
| 1 | M1 Pro picks from the yellow rack and places the wafer in the carrier | M1 status = done |
| 2 | acknowledge the M1, check the wafer-in-carrier sensor | sensor on (5 s grace, else fault 3) |
| 3 | conveyor to the laser station (95.0) | move done |
| 4 | laser traces its pattern | laser status = done |
| 5 | acknowledge the laser | 1-2 PLC scans |
| 6 | conveyor to the pick point (170.0); Vision_Result cleared | move done |
| 7 | camera classifies the wafer | 1 -> 8, 2 -> 9, 3 -> fault 4 |
| 8 / 9 | Pro 600 to the blue / black rack | Pro 600 status = done |
| 10 | acknowledge the Pro 600 | 1-2 PLC scans |
| 11 | conveyor back to the datum (0) | move done |
| 12 | check the carrier reached the datum | next wafer -> 1, none left -> 0 (fault 5 if the datum was not seen) |

Steps 2, 5 and 10 last only one or two PLC scans: a poller can miss them, which is exactly the polling error this
project measures.

## Fault codes (Fault_Code)

| Code | Meaning |
|---|---|
| 1 | a bridge reported status 99 |
| 2 | rack empty at START |
| 3 | no wafer in the carrier after the M1 placed it |
| 4 | vision found no tape |
| 5 | carrier did not return to the datum |

## Coils (numbered as in the map; protocol address = n - 1)

| n | Name | n | Name |
|---|---|---|---|
| 1 | vac_on (Pro 600 cup) | 10 | blue rack level 2 |
| 2 | vac_blow | 11 | black rack level 1 |
| 3 | start_cmd | 12 | black rack level 2 |
| 4 | fault_reset | 13 | carrier at datum |
| 5 | fault | 14 | wafer in carrier |
| 6 | E-stop OK | 15 | vacuum present |
| 7 | yellow rack level 1 | 16 | conveyor homed |
| 8 | yellow rack level 2 | 17 | home request |
| 9 | blue rack level 1 | | |

## Stage times used by the stand-in PLC

Measured by the cell team on **bench 1**, which runs the same PLC program (cell log, 2026-09-24 runs): M1 pick and
place 21 s (level 1) / 30 s (level 2), conveyor to laser 4.8 s, laser 4.9 s, conveyor to pick point 3.8 s, Pro 600
sort 22 s, carrier return 8.5 s: about 135-150 s per two-wafer run. Bench 3's own times have not been measured yet;
its robots have their own taught points, so they may differ.

## Not on Modbus

The conveyor's measured position, the motion-done flags and the robots' joint angles are not exposed as registers.
The edge infers the carrier's station from the step.
