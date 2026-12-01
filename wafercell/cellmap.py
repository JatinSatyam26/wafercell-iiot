# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
The cell PLC's Modbus map, in one place (see docs/cell_modbus_map.md).

The PLC program and the map are the cell team's (Alonso Preciado Martinez);
this module only names the addresses so the stand-in PLC, the read-only
poller and the edge node decode them identically.

Addresses are pymodbus PROTOCOL addresses: holding register 400001 -> 0,
coil 000001 -> 0.
"""

# ---- holding registers
HR = {
    'p6_cmd': 0,          # Cmd_Word       Pro 600 job: 1 blue rack, 4 black rack, 2 home
    'p6_status': 1,       # Status_Word
    'm1_cmd': 10,         # Cmd_Word_2     M1 Pro job: 1 yellow L1, 3 yellow L2, 2 home
    'm1_status': 11,      # Status_Word_2
    'laser_cmd': 20,      # Cmd_Word_3     laser job: 1 mark, 2 home
    'laser_status': 21,   # Status_Word_3
    'step': 30,           # Step_Mirror
    'm1_state': 31,       # M1_State_Mirror   (bench 3 program: the M1's own state machine)
    'p6_state': 32,       # Pro_State_Mirror  (bench 3 program)
    'vision': 40,         # Vision_Result
    'fault_code': 50,     # Fault_Code
    'pass_count': 51,     # Pass_Count
    'reject_count': 52,   # Reject_Count
    'heartbeat': 60,      # PLC_Heartbeat (bench 3 program: +1 a second while the PLC runs)
}
HR_BY_ADDR = {a: n for n, a in HR.items()}
HR_READ_COUNT = 53        # one FC03 read of 0..52 covers every register above

# ---- coils (map number n -> protocol address n - 1)
COIL = {
    'vac_on': 0, 'vac_blow': 1, 'start_cmd': 2, 'fault_reset': 3, 'fault': 4, 'estop_ok': 5,
    'yellow_l1': 6, 'yellow_l2': 7, 'blue_l1': 8, 'blue_l2': 9, 'black_l1': 10, 'black_l2': 11,
    'carrier_datum': 12, 'disk_in_carrier': 13, 'vac_present': 14, 'homed': 15, 'home_req': 16,
}
COIL_BY_ADDR = {a: n for n, a in COIL.items()}
COIL_READ_COUNT = 17

# ---- values
IDLE, BUSY, DONE, FAULT = 0, 1, 2, 99
STATUS_NAMES = {IDLE: 'idle', BUSY: 'busy', DONE: 'done', 3: 'clear', FAULT: 'FAULT'}   # 3 CLEAR: bench 3

M1_JOBS = {1: 'pick yellow level 1 (bench 3: and hold)', 2: 'go home', 3: 'pick yellow level 2 (bench 3: and hold)',
           5: 'place the held wafer in the carrier (bench 3)'}
P6_JOBS = {1: 'place in blue rack', 2: 'go home', 4: 'place in black rack'}
LASER_JOBS = {1: 'mark', 2: 'home and park'}

# Step names cover both programs: bench 3 (no laser: 0, 90, 1, 2, 6, 7, 8/9, 11, 12) and the original
# bench (adds the laser steps 3-5 and the acknowledge step 10).
STEP_NAMES = {
    0: 'idle', 1: 'carrier at load point, M1 Pro loading', 2: 'checking wafer in carrier',
    3: 'conveyor to laser', 4: 'laser marking', 5: 'laser complete', 6: 'conveyor to pick point',
    7: 'vision inspection', 8: 'Pro 600 to blue rack (pass)', 9: 'Pro 600 to black rack (reject)',
    10: 'Pro 600 complete', 11: 'conveyor to load point', 12: 'check carrier home', 90: 'homing conveyor',
}
VISION_NAMES = {0: '-', 1: 'pass (blue)', 2: 'reject (green)', 3: 'NO TAPE'}
FAULT_TEXT = {                 # bench 3 program; codes 1-5 mean the same on the original bench
    0: '', 1: 'a device reported status 99', 2: 'yellow rack empty when a wafer was needed',
    3: 'wafer not detected in carrier', 4: 'vision found no tape', 5: 'carrier did not return to the load point',
    6: 'M1 Pro did not report done in time', 7: 'M1 Pro status did not return to 0 after the job',
    8: 'Pro 600 did not report done in time', 9: 'Pro 600 status did not return to 0 after the job',
    10: 'no vision result in time', 11: 'conveyor move or homing timed out',
    12: 'device not ready when a job was due', 13: 'E-stop opened during a cycle',
    14: 'a device went from busy to idle without reporting done', 15: 'carrier not empty when the M1 Pro was about to place',
}
