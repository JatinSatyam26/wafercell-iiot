#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Fake Micro850 v2: a Modbus TCP server that runs the cell's six-state sequencer,
answers it the way the two bridge scripts do, and writes a ground-truth log of
every register change with absolute UTC timestamps.

    python fake_plc.py --port 5020 --cycles 0 --run-id 2026-10-06-fake-250ms

Register map = the bench's (protocol addresses; CCW shows them as 400001 etc.;
Ignition addresses them as HR1/HR2/HR11/HR12 and C1/C2):
    holding  0 / 1    Pro 600  Cmd_Word   / Status_Word
    holding 10 / 11   M1 Pro   Cmd_Word_2 / Status_Word_2
    holding 20 / 21   reserved for the conveyor - always 0
    coils    0 / 1    Vac_On / Vac_Blow
Status codes: 0 idle, 1 busy, 2 done, 99 fault.

The sequencer (verbatim from the cell notes, Structured Text):
    0 idle -> Start_Cmd ->
    1 Cmd_Word_2 := 1,      wait Status_Word_2 = 2
    2 Cmd_Word_2 := 0,      wait Status_Word_2 = 0
    3 Run_Cmd := TRUE,      wait Move_Done            (conveyor index)
    4 Cmd_Word := 1,        wait Status_Word = 2
    5 Cmd_Word := 0,        wait Status_Word = 0      -> 0

Step, Start_Cmd, Run_Cmd and Move_Done are internal to the PLC and are NOT on
Modbus, exactly as on the bench. So during state 3 every register reads zero:
the belt phase is invisible to a Modbus reader, which must infer it from the
order of events.

The Pro 600 bridge drives the vacuum coils itself: Vac_On at PICK, then at
DROP Vac_On off and a Vac_Blow pulse (Bridge.py). Timings default to the
bench's tuned values where the notes give them and to plausible move times
where they do not; all are flags.

What v2 adds over v1
--------------------
* Ground truth. Every register/coil change, Step change, cycle start/end and
  fault is appended to a JSONL file with an absolute UTC timestamp, a
  nanosecond epoch time and a monotonic clock reading. The timestamp is taken
  the instant the new value becomes visible to Modbus readers (inside the same
  lock the server reads under), so a poller's observation can be compared with
  the exact moment the value changed. This file is the reference the term
  paper's capture-rate and timestamp-error figures are computed against.
* Run identity. --run-id names the run; it is written into every record and
  defaults to the UTC start time.
* Read-only evidence. By default the fake PLC REJECTS every Modbus write
  (function codes 5, 6, 15, 16, 22, 23) with ILLEGAL_FUNCTION and logs it as a
  write_attempt record, so "zero writes reached the PLC" is something the run
  can prove. --allow-writes accepts them (still logged), as the real Micro850
  would.
* Poll load. Every --load-interval seconds a load record counts the Modbus
  requests served per function code, which gives the "added Modbus load"
  figure.
* Dwell control. --bridge-latency sets how long the 'done' state stays visible
  before the bridge acknowledges it (the shortest state in the handshake, and
  the one a slow poller misses first). --time-scale shrinks the motion times
  for long many-cycle runs without changing the handshake dwells.
* pymodbus 3.15 port. The old ModbusSlaveContext datastore is a deprecated
  shim in pymodbus 3.15 that cannot be written from user code, so the server
  now uses SimDevice with an access action that serves a lock-protected
  register image.
"""
import argparse
import json
import logging
import os
import platform
import socket
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

VENV_SP = Path.home() / 'venvs' / 'wafer_shadow' / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'site-packages'
if VENV_SP.exists() and str(VENV_SP) not in sys.path:
    sys.path.insert(0, str(VENV_SP))

import pymodbus  # noqa: E402
from pymodbus.constants import ExcCodes  # noqa: E402
from pymodbus.server import StartTcpServer  # noqa: E402
from pymodbus.simulator import DataType, SimData, SimDevice  # noqa: E402
from pymodbus.simulator.simutils import SimUtils  # noqa: E402

P6_CMD, P6_STAT, M1_CMD, M1_STAT = 0, 1, 10, 11
VAC_ON, VAC_BLOW = 0, 1
IDLE, BUSY, DONE, FAULT = 0, 1, 2, 99
N_HR, N_CO = 64, 16
READ_FC = {1: 'fc01_read_coils', 2: 'fc02_read_discrete', 3: 'fc03_read_holding', 4: 'fc04_read_input'}
WRITE_FC = {5, 6, 15, 16, 22, 23}
HR_NAMES = {P6_CMD: 'p6_cmd', P6_STAT: 'p6_status', M1_CMD: 'm1_cmd', M1_STAT: 'm1_status'}
CO_NAMES = {VAC_ON: 'vac_on', VAC_BLOW: 'vac_blow'}


def utc_iso(t_ns):
    return datetime.fromtimestamp(t_ns / 1e9, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f') + 'Z'


class TruthLog:
    """Append-only JSONL ground truth. Each line is flushed so a Ctrl+C loses nothing."""

    def __init__(self, path, run_id):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.path, 'a', encoding='utf-8', buffering=1)
        self.run_id = run_id
        self.seq = 0
        self.lock = threading.Lock()

    def write(self, kind, t_ns=None, mono_ns=None, **fields):
        t_ns = t_ns if t_ns is not None else time.time_ns()
        mono_ns = mono_ns if mono_ns is not None else time.monotonic_ns()
        with self.lock:
            self.seq += 1
            rec = {'run_id': self.run_id, 'seq': self.seq, 'kind': kind,
                   'ts_utc': utc_iso(t_ns), 't_ns': t_ns, 'mono_ns': mono_ns, **fields}
            self.f.write(json.dumps(rec, separators=(',', ':')) + '\n')
        return rec

    def close(self):
        self.f.close()


class FakeCell:
    def __init__(self, a, truth):
        self.a = a
        self.truth = truth
        self.image_lock = threading.Lock()
        self.hr_image = [0] * N_HR
        self.co_image = [False] * N_CO
        self.load = Counter()
        self.load_lock = threading.Lock()
        self.t0 = time.time()
        self.step = 0
        self.cycle = 0
        self.faults = 0
        self.completed = 0
        self.t_enter = time.time()
        self.t_fault = None
        self.p6_marks = set()
        self._finished = False

    # ------------------------------------------------------------ Modbus side
    async def action(self, function_code, start_address, address, count, current_registers, set_values):
        """Called by pymodbus on every request: serve the image, refuse or log writes."""
        with self.load_lock:
            self.load[READ_FC.get(function_code, f'fc{function_code:02d}')] += 1
        if set_values is not None or function_code in WRITE_FC:
            self.truth.write('write_attempt', function_code=function_code, addr=address,
                             count=count, values=list(set_values or []),
                             accepted=bool(self.a.allow_writes))
            self.log(f'WRITE ATTEMPT fc{function_code:02d} addr {address} values {set_values}'
                     f' -> {"accepted" if self.a.allow_writes else "rejected"}')
            if not self.a.allow_writes:
                return ExcCodes.ILLEGAL_FUNCTION
            self._apply_external_write(function_code, address, list(set_values or []))
        with self.image_lock:
            if function_code in (1, 5, 15):
                current_registers[:1] = SimUtils.bitsToRegisters(self.co_image)
            elif function_code in (3, 6, 16, 22, 23):
                current_registers[:N_HR] = self.hr_image
        return None

    def _apply_external_write(self, fc, address, values):
        if fc in (5, 15):
            for i, v in enumerate(values):
                self.co(address + i, bool(v), source='external')
        else:
            for i, v in enumerate(values):
                self.hr(address + i, int(v), source='external')

    def device(self):
        return SimDevice(
            id=0,
            use_bit_addressing=True,
            simdata=([SimData(0, count=N_CO, values=False, datatype=DataType.BITS)],
                     [SimData(0, count=16, values=False, datatype=DataType.BITS)],
                     [SimData(0, count=N_HR, values=0, datatype=DataType.REGISTERS)],
                     [SimData(0, count=16, values=0, datatype=DataType.REGISTERS)]),
            action=self.action)

    # ------------------------------------------------------------ registers
    def hr(self, addr, val=None, source='sequencer'):
        if val is None:
            with self.image_lock:
                return self.hr_image[addr]
        val = int(val)
        with self.image_lock:
            old = self.hr_image[addr]
            if old == val:
                return
            self.hr_image[addr] = val
            t_ns, mono_ns = time.time_ns(), time.monotonic_ns()   # visible from this instant
        self.truth.write('reg', t_ns, mono_ns, table='hr', addr=addr, name=HR_NAMES.get(addr),
                         old=old, new=val, step=self.step, cycle=self.cycle, source=source)
        self.log(f'holding[{addr:2d}] {old} -> {val}')

    def co(self, addr, val=None, source='sequencer'):
        if val is None:
            with self.image_lock:
                return self.co_image[addr]
        val = bool(val)
        with self.image_lock:
            old = self.co_image[addr]
            if old == val:
                return
            self.co_image[addr] = val
            t_ns, mono_ns = time.time_ns(), time.monotonic_ns()
        self.truth.write('coil', t_ns, mono_ns, table='co', addr=addr, name=CO_NAMES.get(addr),
                         old=int(old), new=int(val), step=self.step, cycle=self.cycle, source=source)
        self.log(f'coil[{addr}] {int(old)} -> {int(val)}')

    def log(self, msg):
        if self.a.quiet:
            return
        t = time.time() - self.t0
        print(f'[{t:8.3f}s] {msg}', flush=True)

    # ------------------------------------------------------------ sequencer
    def scaled(self, seconds):
        return seconds * self.a.time_scale

    def enter(self, step, note=None):
        old = self.step
        self.step = step
        self.t_enter = time.time()
        self.truth.write('step', old=old, new=step, cycle=self.cycle, note=note)
        self.log(f'--- Step := {step}' + (f'  ({note})' if note else ''))

    def since(self):
        return time.time() - self.t_enter

    def flush_load(self):
        with self.load_lock:
            snapshot, self.load = dict(self.load), Counter()
        self.truth.write('load', interval_s=self.a.load_interval, requests=snapshot)

    def run(self):
        a = self.a
        lat = a.bridge_latency
        next_start = self.t0 + self.scaled(a.start_delay)
        next_load = time.time() + a.load_interval
        self.log(f'fake Micro850 up on {a.host}:{a.port}; run {a.run_id}; first cycle in '
                 f'{self.scaled(a.start_delay):.1f} s, {"endless" if a.cycles == 0 else str(a.cycles)} cycle(s); '
                 f'writes {"ACCEPTED" if a.allow_writes else "rejected"}')
        while True:
            time.sleep(a.tick)
            now = time.time()
            if now >= next_load:
                self.flush_load()
                next_load = now + a.load_interval
            s = self.step
            if s == 0:
                if now >= next_start and (a.cycles == 0 or self.cycle < a.cycles):
                    self.cycle += 1
                    self.truth.write('cycle_start', cycle=self.cycle)
                    self.log(f'===== cycle {self.cycle}: Start_Cmd (button)')
                    self.enter(1, 'M1 Pro job 1')
                    self.hr(M1_CMD, 1)
                elif a.cycles and self.cycle >= a.cycles and not self._finished:
                    self._finished = True
                    self.truth.write('all_cycles_done', cycles=self.cycle, completed=self.completed, faults=self.faults)
                    self.log('all cycles done; holding idle (Ctrl+C to stop)')
                    if a.exit_when_done:
                        return
            elif s == 1:                                      # M1 Pro job 1, the fake bridge answers
                d = self.since()
                if d > lat and self.hr(M1_STAT) == IDLE:
                    self.hr(M1_STAT, BUSY)
                if (a.fault_m1_cycle == self.cycle or (a.fault_every and self.cycle % a.fault_every == 0)) \
                        and d > self.scaled(a.m1_job) * 0.6 and self.hr(M1_STAT) == BUSY:
                    self.hr(M1_STAT, FAULT)                   # e.g. the rotate-out stalled
                    self.faults += 1
                    self.t_fault = time.time()
                    self.truth.write('fault', cycle=self.cycle, station='m1pro', code=FAULT)
                    self.log('M1 bridge: FAULT 99 - sequencer holds at Step 1 (as on the bench)')
                if self.hr(M1_STAT) == FAULT:
                    if a.fault_hold and time.time() - self.t_fault > self.scaled(a.fault_hold):
                        self.truth.write('fault_recovered', cycle=self.cycle, station='m1pro',
                                         held_s=round(time.time() - self.t_fault, 3))
                        self.log('operator recovery: Ctrl+C bridges, force Step/Cmd to 0, clear coils')
                        self.hr(M1_CMD, 0)
                        self.hr(M1_STAT, 0)
                        self.enter(0, 'operator recovery')
                        next_start = time.time() + self.scaled(a.cycle_gap)
                    continue
                if d > self.scaled(a.m1_job) and self.hr(M1_STAT) == BUSY:
                    self.hr(M1_STAT, DONE)
                if self.hr(M1_STAT) == DONE:
                    self.enter(2, 'acknowledge M1 Pro')
                    self.hr(M1_CMD, 0)
            elif s == 2:                                      # acknowledge M1 Pro
                if self.since() > lat and self.hr(M1_STAT) == DONE:
                    self.hr(M1_STAT, IDLE)
                if self.hr(M1_STAT) == IDLE:
                    self.enter(3, 'Run_Cmd := TRUE (internal): MC_MoveRelative 170 @ 20')
            elif s == 3:                                      # conveyor index; nothing visible on Modbus
                if self.since() > self.scaled(a.belt):
                    self.enter(4, 'Move_Done (internal); Pro 600 job 1')
                    self.hr(P6_CMD, 1)
                    self.p6_marks = set()
            elif s == 4:                                      # Pro 600 job 1 with the vacuum coils
                d = self.since()
                if d > lat and self.hr(P6_STAT) == IDLE:
                    self.hr(P6_STAT, BUSY)
                t_pick = self.scaled(a.p6_approach)
                t_lift = t_pick + self.scaled(a.p6_settle)
                t_drop = t_lift + self.scaled(a.p6_traverse)
                t_blow_off = t_drop + a.p6_blow               # the blow pulse is a valve time, never scaled
                t_done = t_blow_off + self.scaled(a.p6_return)
                if d > t_pick and 'pick' not in self.p6_marks:
                    self.p6_marks.add('pick')
                    self.co(VAC_ON, True)
                if d > t_drop and 'drop' not in self.p6_marks:
                    self.p6_marks.add('drop')
                    self.co(VAC_ON, False)
                    self.co(VAC_BLOW, True)
                if d > t_blow_off and 'blow' not in self.p6_marks:
                    self.p6_marks.add('blow')
                    self.co(VAC_BLOW, False)
                if d > t_done and self.hr(P6_STAT) == BUSY:
                    self.hr(P6_STAT, DONE)
                if self.hr(P6_STAT) == DONE:
                    self.enter(5, 'acknowledge Pro 600')
                    self.hr(P6_CMD, 0)
            elif s == 5:                                      # acknowledge Pro 600, cycle complete
                if self.since() > lat and self.hr(P6_STAT) == DONE:
                    self.hr(P6_STAT, IDLE)
                if self.hr(P6_STAT) == IDLE:
                    self.completed += 1
                    self.truth.write('cycle_end', cycle=self.cycle, result='ok')
                    self.log(f'===== cycle {self.cycle} complete: Start_Cmd := FALSE')
                    self.enter(0, 'cycle complete')
                    next_start = time.time() + self.scaled(a.cycle_gap)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1', help='bind address; 127.0.0.1 keeps the fake off every real network')
    ap.add_argument('--port', type=int, default=5020, help='502 is the real PLC port; 5020 avoids clashing with it')
    ap.add_argument('--cycles', type=int, default=0, help='0 = run forever')
    ap.add_argument('--exit-when-done', action='store_true', help='exit after --cycles instead of holding idle')
    ap.add_argument('--start-delay', type=float, default=5.0)
    ap.add_argument('--cycle-gap', type=float, default=6.0, help='idle between cycles; the bench waits for a button')
    ap.add_argument('--m1-job', type=float, default=22.0, help='s for the SCARA transfer, 8 moves at SpeedFactor 15')
    ap.add_argument('--belt', type=float, default=8.5, help='s for MC_MoveRelative 170 @ 20 (Distance / Velocity)')
    ap.add_argument('--p6-approach', type=float, default=5.0, help='s HOME -> APPROACH -> PICK')
    ap.add_argument('--p6-settle', type=float, default=2.0, help='s vacuum settle at PICK (Bridge.py sleeps 2.0)')
    ap.add_argument('--p6-traverse', type=float, default=7.0, help='s lift, traverse, descend to DROP')
    ap.add_argument('--p6-blow', type=float, default=0.5, help='s Vac_Blow pulse (notes: 0.5, code: 0.1); never time-scaled')
    ap.add_argument('--p6-return', type=float, default=5.0, help='s DROP_OVER -> HOME')
    ap.add_argument('--fault-m1-cycle', type=int, default=0, help='inject Status 99 on the M1 Pro in this cycle (0 = never)')
    ap.add_argument('--fault-every', type=int, default=0, help='inject Status 99 on the M1 Pro every Nth cycle (0 = never)')
    ap.add_argument('--fault-hold', type=float, default=8.0, help='s the fault is held before the fake operator recovers')
    # v2
    ap.add_argument('--run-id', default=None, help='name of this run; default = UTC start time + "-fake"')
    ap.add_argument('--truth-log', default=None, help='JSONL ground-truth path; default runs/<run-id>/truth.jsonl')
    ap.add_argument('--bridge-latency', type=float, default=0.15,
                    help="s before a bridge reacts: sets how long 'done' stays visible before it is acknowledged")
    ap.add_argument('--time-scale', type=float, default=1.0,
                    help='multiply motion/idle times by this (0.1 = 10x faster cycles); handshake dwells and the blow pulse are unchanged')
    ap.add_argument('--tick', type=float, default=0.005, help='s between sequencer scans (v1 used 0.02)')
    ap.add_argument('--load-interval', type=float, default=10.0, help='s between Modbus request-count records')
    ap.add_argument('--allow-writes', action='store_true', help='accept Modbus writes (still logged); default rejects them')
    ap.add_argument('--quiet', action='store_true', help='no per-event console output (the truth log is unaffected)')
    a = ap.parse_args()

    start_ns = time.time_ns()
    if not a.run_id:
        a.run_id = datetime.fromtimestamp(start_ns / 1e9, tz=timezone.utc).strftime('%Y-%m-%dT%H%M%SZ') + '-fake'
    if not a.truth_log:
        a.truth_log = str(Path(__file__).resolve().parent.parent / 'runs' / a.run_id / 'truth.jsonl')

    logging.getLogger('pymodbus').setLevel(logging.ERROR)    # silence the v4 deprecation banners
    truth = TruthLog(a.truth_log, a.run_id)
    truth.write('run_start', start_ns, args=vars(a), pymodbus=pymodbus.__version__,
                python=platform.python_version(), host=socket.gethostname(), pid=os.getpid(),
                register_map={'hr': HR_NAMES, 'co': CO_NAMES},
                note='t_ns is the instant a value became visible to Modbus readers')

    cell = FakeCell(a, truth)
    server = threading.Thread(target=StartTcpServer,
                              kwargs=dict(context=cell.device(), address=(a.host, a.port)), daemon=True)
    server.start()
    time.sleep(0.5)
    print(f'truth log: {a.truth_log}', flush=True)
    reason = 'completed'
    try:
        cell.run()
    except KeyboardInterrupt:
        reason = 'interrupted'
        print('\nstopped', flush=True)
    finally:
        cell.flush_load()
        truth.write('run_end', reason=reason, cycles_started=cell.cycle, cycles_completed=cell.completed,
                    faults=cell.faults, duration_s=round((time.time_ns() - start_ns) / 1e9, 3))
        truth.close()


if __name__ == '__main__':
    main()
