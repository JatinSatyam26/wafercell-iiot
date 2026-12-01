# Bench 2 ("Cell 3"): what this project reads from the PLC

Summary of the cell team's Micro850 program and register map (Alonso Preciado Martinez, sequencer
"Cell 3 Sequencer - Forward, Return, Loop and Stop", loaded on bench 2's PLC 2026-11-26), written down
here only so the read-only edge can decode it. The PLC program itself is not in this repository.

PLC: `192.168.10.30`, Modbus TCP port 502 (bench 1 was `.10`). The edge uses **only** function codes
01 (Read Coils) and 03 (Read Holding Registers).

## Holding registers (protocol address = 4xxxxx - 400001)

| Address | CCW | Name | Meaning |
|---|---|---|---|
| 0 | 400001 | Cmd_Word | Pro 600 job: 1 / 4 forward, 5 / 6 / 7 return, 2 home |
| 1 | 400002 | Status_Word | Pro 600: 0 idle, 1 busy, 2 done, **3 CLEAR** (wafer lifted, the line may go), 99 fault |
| 10 | 400011 | Cmd_Word_2 | M1 Pro job: 1 / 3 pick and hold, 5 place, 6 / 7 return to yellow L1 / L2, 2 home |
| 11 | 400012 | Status_Word_2 | M1 Pro status, same codes |
| 20 | 400021 | Cmd_Word_3 | laser job (1 = trace the pattern) |
| 21 | 400022 | Status_Word_3 | laser status |
| 30 | 400031 | Step_Mirror | carrier-line step (table below) |
| 40 | 400041 | Vision_Result | 0 cleared, 1 pass (blue tape), 2 reject (green tape), 3 no tape |
| 50 | 400051 | Fault_Code | table below |
| 51 | 400052 | Pass_Count | wafers sent to the blue rack |
| 52 | 400053 | Reject_Count | wafers sent to the black rack |

Addresses 0-50 are confirmed for bench 2 by the cell team's bench-2 bridge scripts and sequencer. Pass_Count
and Reject_Count exist in the bench-2 sequencer; their addresses 51 / 52 are bench 1's and are assumed unchanged.

## Carrier-line steps (Step_Mirror)

| Forward run | | Return run | |
|---|---|---|---|
| 0 | idle | 30 | empty carrier -> pick point |
| 1 | wait for the M1 to load | 31 | wait for the Pro 600 to put a wafer on |
| 2 | wafer in carrier? | 32 | carrier -> datum |
| 3 | -> laser | 33 | datum check |
| 4 / 5 | laser | 34 | wafer in carrier? choose a yellow slot |
| 6 | -> pick point | 35 | wait for the M1 to lift it out |
| 7 | camera | 36 | end of the return run (loop or stop) |
| 8 / 9 | Pro 600 -> blue / black rack | 37 | nothing left: empty carrier -> datum |
| 11 | -> datum | 90 | home the conveyor |
| 12 | datum check, next wafer | | |

START chooses the direction: wafers in the yellow rack -> forward; yellow empty and wafers in blue/black ->
return. With Loop_Mode on, the cell alternates forward and return runs.

## Fault codes (Fault_Code)

| Code | Meaning |
|---|---|
| 1 | a bridge reported status 99 |
| 2 | START with no wafers anywhere |
| 3 | no wafer in the carrier 5 s after it should be there |
| 4 | vision found no tape |
| 5 | carrier did not return to the datum |
| 6 | E-stop pressed during a run |
| 7 | return: wafer not seen in the yellow rack after the M1 put it there |
| 8 | return: yellow rack already full |

## Coils (as on bench 1; numbered as in the map, protocol address = n - 1)

1 vac_on, 2 vac_blow, 3 start_cmd, 4 fault_reset, 5 fault, 6 estop_ok, 7 / 8 yellow L1 / L2,
9 / 10 blue L1 / L2, 11 / 12 black L1 / L2, 13 carrier_datum, 14 disk_in_carrier, 15 vac_present,
16 homed, 17 home_req. Bench 2's new Loop_Mode and Stop_Cmd are suggested for coils 19 / 20; that
mapping is **not confirmed**.

## Not on Modbus

Run_Dir (forward/return), M1_Step and P6_Step are internal to the PLC. The edge infers the run direction
from Step_Mirror (steps 30-37 = return).
