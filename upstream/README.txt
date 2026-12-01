For: Group Project\wafercell-iiot\
Prepared 2026-10-05 from the dobot_cobot_gazebo_twin repository on Jatin's Ubuntu machine.

plc_bridge.py  - src/wafer_cell_shadow/scripts/plc_bridge.py, last changed in commit 4741e89, 2026-09-11.
                 derive_phase() is defined at line 70.
fake_plc.py    - NOT included: its last change was 2026-09-10, before 2026-09-22,
                 so the copy you already have is current.

derive_phase() is a pure function. It needs only two constants defined above it in the same
file: IDLE, BUSY, DONE, FAULT = 0, 1, 2, 99 (line 55) and M1_HALF (line 67). It uses no ROS
and no Modbus. The rest of plc_bridge.py is a ROS 2 node that also imports shadow_common
from the repo; the edge node does not need that part to reuse derive_phase().
