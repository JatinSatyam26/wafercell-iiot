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
    'vision': 40,         # Vision_Result
    'fault_code': 50,     # Fault_Code
    'pass_count': 51,     # Pass_Count
    'reject_count': 52,   # Reject_Count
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
STATUS_NAMES = {IDLE: 'idle', BUSY: 'busy', DONE: 'done', FAULT: 'FAULT'}

M1_JOBS = {1: 'pick yellow level 1', 2: 'go home', 3: 'pick yellow level 2'}
P6_JOBS = {1: 'place in blue rack', 2: 'go home', 4: 'place in black rack'}
LASER_JOBS = {1: 'mark', 2: 'home and park'}

STEP_NAMES = {
    0: 'idle', 1: 'M1 pick from yellow', 2: 'M1 complete', 3: 'conveyor to laser',
    4: 'laser marking', 5: 'laser complete', 6: 'conveyor to pick point', 7: 'inspecting',
    8: 'Pro600 to blue rack', 9: 'Pro600 to black rack', 10: 'Pro600 complete',
    11: 'conveyor returning', 12: 'verifying carrier home', 90: 'homing conveyor',
}
VISION_NAMES = {0: '-', 1: 'pass (blue)', 2: 'reject (green)', 3: 'NO TAPE'}
FAULT_TEXT = {
    0: '', 1: 'device status 99', 2: 'rack empty', 3: 'disk not in carrier',
    4: 'vision no tape', 5: 'carrier did not return',
}
