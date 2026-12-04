#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Stand-in Micro850 v3: a Modbus TCP server that looks, register for register,
like the wafer cell's PLC, so the edge, cloud and dashboard can be built and
measured with the cell switched off.

Two ways to drive it:

  SEQUENCER   runs the cell's PLC program (two wafers per START: M1 Pro pick,
              laser, camera, Pro 600 sort, carrier return) together with the
              robot, laser and vision bridges, the rack and carrier sensors and
              an operator who presses START, restocks the racks and resets
              faults.
                  python sim/fake_plc.py
                  python sim/fake_plc.py --cycles 6 --fault 3@2 --fault 4@4.2 --time-scale 0.2
                  python sim/fake_plc.py --cycles 3 --drop 2.2     # a silent Pro 600 drop

  REPLAY      plays back a log written by the cell's own logger (Run_logger
              CSV: one row per second plus one per step change), writing the
              PLC columns into the same registers.
                  python sim/fake_plc.py --replay <cell_log.csv> --speed 4

Register map: wafercell/cellmap.py and docs/cell_modbus_map.md. The PLC
program, the map and the robot bridges are the work of Alonso Preciado
Martinez; this file imitates their behaviour from the outside.

Kept from v2
------------
* Ground truth: every register/coil change is appended to runs/<run-id>/truth.jsonl
  with the UTC instant it became visible to Modbus readers.
* Writes are REJECTED (ILLEGAL_FUNCTION) and logged as write_attempt records
  unless --allow-writes, so "no write reached the PLC" is provable per run.
* Load records: Modbus requests served per function code every --load-interval s.
* Binds 127.0.0.1:5020 by default, so it can never appear on the cell LAN.

A "cycle" in the logs is one START (two wafers), matching run_no in the cell's
own logger; disk_no counts wafers within it.
"""
import argparse
import csv
import json
import logging
import os
import platform
import random
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pymodbus  # noqa: E402
from pymodbus.constants import ExcCodes  # noqa: E402
from pymodbus.server import StartTcpServer  # noqa: E402
from pymodbus.simulator import DataType, SimData, SimDevice  # noqa: E402
from pymodbus.simulator.simutils import SimUtils  # noqa: E402

from wafercell.cellmap import (BUSY, COIL, COIL_BY_ADDR, DONE, FAULT, FAULT_TEXT, HR,  # noqa: E402
                               HR_BY_ADDR, IDLE, STATUS_NAMES, STEP_NAMES)

N_HR, N_CO = 64, 32
READ_FC = {1: 'fc01_read_coils', 2: 'fc02_read_discrete', 3: 'fc03_read_holding', 4: 'fc04_read_input'}
WRITE_FC = {5, 6, 15, 16, 22, 23}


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


class PlcImage:
    """The register/coil image served to Modbus clients, plus the truth logging of every change."""

    def __init__(self, a, truth, context):
        self.a = a
        self.truth = truth
        self.context = context                  # callable -> dict(step=, cycle=, disk=) for each record
        self.lock = threading.Lock()
        self.hr_image = [0] * N_HR
        self.co_image = [False] * N_CO
        self.load = Counter()
        self.load_lock = threading.Lock()
        self.t0 = time.time()

    # ---- Modbus side
    async def action(self, function_code, start_address, address, count, current_registers, set_values):
        """Called by pymodbus on every request: serve the image, refuse (or log) writes."""
        with self.load_lock:
            self.load[READ_FC.get(function_code, f'fc{function_code:02d}')] += 1
        if set_values is not None or function_code in WRITE_FC:
            self.truth.write('write_attempt', function_code=function_code, addr=address, count=count,
                             values=list(set_values or []), accepted=bool(self.a.allow_writes))
            self.log(f'WRITE ATTEMPT fc{function_code:02d} addr {address} values {set_values}'
                     f' -> {"accepted" if self.a.allow_writes else "rejected"}')
            if not self.a.allow_writes:
                return ExcCodes.ILLEGAL_FUNCTION
            for i, v in enumerate(list(set_values or [])):
                if function_code in (5, 15):
                    self.co(address + i, bool(v), source='external')
                else:
                    self.hr(address + i, int(v), source='external')
        with self.lock:
            if function_code in (1, 5, 15):
                current_registers[:N_CO // 16] = SimUtils.bitsToRegisters(self.co_image)
            elif function_code in (3, 6, 16, 22, 23):
                current_registers[:N_HR] = self.hr_image
        return None

    def device(self):
        return SimDevice(
            id=0, use_bit_addressing=True,
            simdata=([SimData(0, count=N_CO, values=False, datatype=DataType.BITS)],
                     [SimData(0, count=16, values=False, datatype=DataType.BITS)],
                     [SimData(0, count=N_HR, values=0, datatype=DataType.REGISTERS)],
                     [SimData(0, count=16, values=0, datatype=DataType.REGISTERS)]),
            action=self.action)

    # ---- image access (names from cellmap, or raw addresses)
    def hr(self, key, val=None, source='sequencer', **extra):
        addr = HR[key] if isinstance(key, str) else key
        if val is None:
            with self.lock:
                return self.hr_image[addr]
        val = int(val)
        with self.lock:
            old = self.hr_image[addr]
            if old == val:
                return
            self.hr_image[addr] = val
            t_ns, mono_ns = time.time_ns(), time.monotonic_ns()     # visible from this instant
        self.truth.write('reg', t_ns, mono_ns, table='hr', addr=addr, name=HR_BY_ADDR.get(addr),
                         old=old, new=val, source=source, **self.context(), **extra)
        self.log(f'HR[{addr:2d}] {HR_BY_ADDR.get(addr, "?"):13s} {old} -> {val}')

    def co(self, key, val=None, source='sequencer', **extra):
        addr = COIL[key] if isinstance(key, str) else key
        if val is None:
            with self.lock:
                return self.co_image[addr]
        val = bool(val)
        with self.lock:
            old = self.co_image[addr]
            if old == val:
                return
            self.co_image[addr] = val
            t_ns, mono_ns = time.time_ns(), time.monotonic_ns()
        self.truth.write('coil', t_ns, mono_ns, table='co', addr=addr, name=COIL_BY_ADDR.get(addr),
                         old=int(old), new=int(val), source=source, **self.context(), **extra)
        self.log(f'C[{addr:2d}]  {COIL_BY_ADDR.get(addr, "?"):15s} {int(old)} -> {int(val)}')

    def flush_load(self):
        with self.load_lock:
            snapshot, self.load = dict(self.load), Counter()
        self.truth.write('load', interval_s=self.a.load_interval, requests=snapshot)

    def log(self, msg):
        if not self.a.quiet:
            print(f'[{time.time() - self.t0:8.3f}s] {msg}', flush=True)


# =============================================================== sequencer mode
class Bridge:
    """One of the cell's bridge scripts as seen from Modbus: it polls its Cmd
    register, answers Status 1 (busy), then 2 (done) or 99 (fault), and goes
    back to 0 once the PLC clears Cmd. `plan(job)` returns the job's duration,
    timed side effects [(seconds, fn)] and an optional failure time."""

    def __init__(self, cell, name, cmd, stat, plan):
        self.cell, self.name, self.cmd, self.stat, self.plan = cell, name, cmd, stat, plan
        self.reset()

    def reset(self):
        self.job = 0
        self.t_job = self.t_seen = self.fail_t = None
        self.duration = 0.0
        self.effects = []

    def tick(self, now):
        img, lat = self.cell.img, self.cell.a.bridge_latency
        cmd, st = img.hr(self.cmd), img.hr(self.stat)
        if st == IDLE and self.job == 0:
            if cmd == 0:
                self.t_seen = None
                return
            self.t_seen = self.t_seen or now
            if now - self.t_seen >= lat:                       # the bridge's poll noticed the job
                self.job, self.t_job = cmd, now
                self.duration, self.effects, self.fail_t = self.plan(cmd)
                self.effects = sorted(self.effects, key=lambda e: e[0])
                img.hr(self.stat, BUSY, source=self.name)
            return
        if st == BUSY:
            dt = now - self.t_job
            while self.effects and self.effects[0][0] <= dt:
                self.effects.pop(0)[1]()
            if self.fail_t is not None and dt >= self.fail_t:
                img.hr(self.stat, FAULT, source=self.name)
                self.cell.truth.write('bridge_fault', station=self.name, job=self.job, **self.cell.ctx())
            elif dt >= self.duration:
                img.hr(self.stat, DONE, source=self.name)
                self.t_seen = None
            return
        if st == DONE and cmd == 0:
            self.t_seen = self.t_seen or now
            if now - self.t_seen >= lat:                       # the bridge saw Cmd cleared
                img.hr(self.stat, IDLE, source=self.name)
                self.reset()


class CellSim:
    def __init__(self, a, truth):
        self.a = a
        self.truth = truth
        self.img = PlcImage(a, truth, self.ctx)
        self.rng = random.Random(a.seed)
        self.step, self.cycle, self.disk = 0, 0, 0
        self.t_enter = time.time()
        self.wafers = []                        # yellow levels still to process this cycle
        self.level = 0
        self.dest = None                        # 'blue' / 'black' for the wafer at the camera
        self.motion_end = None
        self.vision_at = None
        self.fault_code = 0
        self.t_fault = None
        self.start_req = False
        self.cycle_t0 = None
        self.completed = self.faults = 0
        self.faults_plan = parse_faults(a)
        self.drops = {(int(c), int(w or 1)) for c, _, w in (d.partition('.') for d in a.drop or [])}
        self.next_start = time.time() + self.s(a.start_delay)
        self.start_release = self.reset_release = None
        self.blow_off_at = None
        self._finished = False
        i = self.img
        self.m1 = Bridge(self, 'm1pro', HR['m1_cmd'], HR['m1_status'], self.plan_m1)
        self.p6 = Bridge(self, 'pro600', HR['p6_cmd'], HR['p6_status'], self.plan_p6)
        self.laser = Bridge(self, 'laser', HR['laser_cmd'], HR['laser_status'], self.plan_laser)
        # power-on state: E-stop healthy, racks stocked, conveyor not yet homed
        i.co('estop_ok', True, source='init')
        i.co('yellow_l1', True, source='init')
        i.co('yellow_l2', True, source='init')

    def ctx(self):
        return {'step': self.step, 'cycle': self.cycle, 'disk': self.disk}

    def s(self, seconds):
        """Motion and idle times scale with --time-scale; handshake dwells do not."""
        return seconds * self.a.time_scale

    def planned_fault(self):
        return self.faults_plan.get((self.cycle, self.disk))

    # ---- bridge behaviour (stage times measured on bench 1, see docs/cell_modbus_map.md)
    def plan_m1(self, job):
        i, a = self.img, self.a
        if job == 2:
            return self.s(a.m1_home), [], None
        level = 1 if job == 1 else 2
        dur = self.s(a.m1_l1 if level == 1 else a.m1_l2)
        effects = [(0.30 * dur, lambda: i.co(f'yellow_l{level}', False, source='m1pro'))]
        if self.planned_fault() != 3:                          # fault 3: the wafer never lands in the carrier
            effects.append((0.90 * dur, lambda: i.co('disk_in_carrier', True, source='m1pro')))
        fail = 0.6 * dur if self.planned_fault() == 1 else None
        return dur, effects, fail

    def plan_p6(self, job):
        i, a = self.img, self.a
        if job == 2:
            return self.s(a.m1_home), [], None
        dur = self.s(a.p6)
        rack = 'blue' if job == 1 else 'black'
        slot = f'{rack}_l1' if not i.co(f'{rack}_l1') else f'{rack}_l2'

        def pick():
            i.co('vac_on', True, source='pro600')

        def lifted():
            i.co('vac_present', True, source='sensor')
            i.co('disk_in_carrier', False, source='sensor')

        def drop():
            i.co('vac_on', False, source='pro600')
            i.co('vac_present', False, source='sensor')
            i.co('vac_blow', True, source='pro600')
            if not falls:
                i.co(slot, True, source='sensor')
            self.blow_off_at = time.time() + a.p6_blow         # a valve pulse, never time-scaled

        # --drop: the wafer catches on the carrier's edge and falls back (seen on bench 3, 2026-12-03). The Pro 600
        # still reports done and the PLC counts the sort; the rack sensor never sees the wafer.
        falls = (self.cycle, self.disk) in self.drops

        def fall_back():
            i.co('disk_in_carrier', True, source='sensor')
            self.truth.write('wafer_fell_back', cycle=self.cycle, disk=self.disk, rack=rack)

        def carrier_leaves():
            i.co('disk_in_carrier', False, source='sensor')   # the sensor stays at the pick point

        events = [(0.23 * dur, pick), (0.32 * dur, lifted), (0.72 * dur, drop)]
        if falls:
            events += [(0.42 * dur, fall_back), (dur, carrier_leaves)]
        return dur, sorted(events, key=lambda e: e[0]), None

    def plan_laser(self, job):
        return self.s(self.a.laser if job == 1 else self.a.m1_home), [], None

    # ---- PLC program
    def enter(self, step, note=None):
        old, self.step, self.t_enter = self.step, step, time.time()
        self.img.hr('step', step)
        self.truth.write('step', old=old, new=step, name=STEP_NAMES.get(step), cycle=self.cycle,
                         disk=self.disk, note=note)

    def since(self):
        return time.time() - self.t_enter

    def move(self, seconds):
        self.motion_end = time.time() + self.s(seconds)

    def moved(self):
        return self.motion_end is not None and time.time() >= self.motion_end

    def raise_fault(self, code, station=None):
        if self.fault_code:
            return
        self.fault_code, self.t_fault = code, time.time()
        self.faults += 1
        self.img.hr('fault_code', code)
        self.img.co('fault', True)
        self.truth.write('fault', code=code, text=FAULT_TEXT.get(code), station=station, **self.ctx())
        self.img.log(f'!!! FAULT {code}: {FAULT_TEXT.get(code)} - sequencer halts at step {self.step}')

    def fault_reset(self):
        """FAULT RESET pressed: the PLC clears the fault and the commands; the operator has
        restarted any faulted bridge and cleared the carrier."""
        i = self.img
        self.truth.write('fault_reset', code=self.fault_code, held_s=round(time.time() - self.t_fault, 3),
                         **self.ctx())
        i.co('fault_reset', True, source='operator')
        for name in ('m1_cmd', 'p6_cmd', 'laser_cmd'):
            i.hr(name, 0)
        for b in (self.m1, self.p6, self.laser):
            i.hr(b.stat, IDLE, source=b.name)
            b.reset()
        for c in ('vac_on', 'vac_blow', 'vac_present', 'disk_in_carrier'):
            i.co(c, False, source='operator')
        i.co('carrier_datum', True, source='operator')          # carrier pushed back to the load point
        i.hr('fault_code', 0)
        i.co('fault', False)
        self.fault_code, self.wafers, self.motion_end = 0, [], None
        self.enter(0, 'fault reset')
        self.end_cycle('fault')

    def begin_cycle(self):
        i = self.img
        self.wafers = [lvl for lvl in (1, 2) if i.co(f'yellow_l{lvl}')]
        if not self.wafers:
            self.raise_fault(2)
            return
        self.next_wafer()

    def next_wafer(self):
        self.disk += 1
        self.level = self.wafers.pop(0)
        self.truth.write('wafer_start', level=self.level, **self.ctx())
        self.enter(1, f'M1 job {1 if self.level == 1 else 3}')
        self.img.hr('m1_cmd', 1 if self.level == 1 else 3)

    def end_cycle(self, result):
        dur = round(time.time() - self.cycle_t0, 3) if self.cycle_t0 else None
        if result == 'ok':
            self.completed += 1
        self.truth.write('cycle_end', cycle=self.cycle, result=result, duration_s=dur)
        self.img.log(f'===== cycle {self.cycle} {result}' + (f' in {dur:.1f} s' if dur else ''))
        self.next_start = time.time() + self.s(self.a.cycle_gap)

    def scan(self, now):
        i, a = self.img, self.a
        if self.blow_off_at and now >= self.blow_off_at:
            i.co('vac_blow', False, source='pro600')
            self.blow_off_at = None
        if self.start_release and now >= self.start_release:
            i.co('start_cmd', False, source='operator')
            self.start_release = None
        if self.reset_release and now >= self.reset_release:
            i.co('fault_reset', False, source='operator')
            self.reset_release = None
        for b in (self.m1, self.p6, self.laser):
            b.tick(now)
        if self.fault_code:
            if i.co('fault_reset'):                            # the PLC sees the RESET button
                self.fault_reset()
            elif a.fault_hold and not self.reset_release and now - self.t_fault >= self.s(a.fault_hold):
                self.truth.write('operator_fault_reset', code=self.fault_code, **self.ctx())
                i.co('fault_reset', True, source='operator')     # a 0.3 s button pulse
                self.reset_release = now + 0.3
            return
        for b in (self.m1, self.p6, self.laser):
            if i.hr(b.stat) == FAULT:
                self.raise_fault(1, station=b.name)
                return
        s = self.step
        if s == 0:
            if self.start_req:
                self.start_req = False
                if not i.co('estop_ok'):
                    return
                if not i.co('homed'):
                    i.co('home_req', True)
                    self.enter(90, 'conveyor not homed')
                    self.move(a.home)
                else:
                    self.begin_cycle()
        elif s == 90:
            if self.moved():
                i.co('homed', True)
                i.co('carrier_datum', True, source='sensor')
                i.co('home_req', False)
                self.begin_cycle()
        elif s == 1:
            if i.hr('m1_status') == DONE:
                self.enter(2, 'acknowledge M1')
                i.hr('m1_cmd', 0)
        elif s == 2:
            if self.since() >= a.ack and i.co('disk_in_carrier'):    # 1-2 scans, as on the bench
                self.enter(3, 'conveyor to laser (95.0)')
                i.co('carrier_datum', False, source='sensor')
                self.move(a.to_laser)
            elif self.since() > a.disk_grace:
                self.raise_fault(3)
        elif s == 3:
            if self.moved():
                self.enter(4, 'laser job 1')
                i.hr('laser_cmd', 1)
        elif s == 4:
            if i.hr('laser_status') == DONE:
                self.enter(5, 'acknowledge laser')
                i.hr('laser_cmd', 0)
        elif s == 5:
            if self.since() >= a.ack:
                self.enter(6, 'conveyor to pick point (170.0)')
                i.hr('vision', 0)
                self.move(a.to_pick)
        elif s == 6:
            if self.moved():
                self.enter(7, 'camera')
                self.vision_at = now + a.vision
        elif s == 7:
            if self.vision_at and now >= self.vision_at:       # the vision bridge writes its vote
                self.vision_at = None
                if self.planned_fault() == 4:
                    res = 3
                else:
                    res = 2 if self.rng.random() < a.reject_rate else 1
                i.hr('vision', res, source='vision')
            v = i.hr('vision')
            if v == 1:
                i.hr('pass_count', i.hr('pass_count') + 1)
                self.enter(8, 'Pro 600 job 1 (blue)')
                i.hr('p6_cmd', 1)
            elif v == 2:
                i.hr('reject_count', i.hr('reject_count') + 1)
                self.enter(9, 'Pro 600 job 4 (black)')
                i.hr('p6_cmd', 4)
            elif v == 3:
                self.raise_fault(4)
        elif s in (8, 9):
            if i.hr('p6_status') == DONE:
                self.enter(10, 'acknowledge Pro 600')
                i.hr('p6_cmd', 0)
        elif s == 10:
            if self.since() >= a.ack:
                self.enter(11, 'conveyor to datum (0)')
                self.move(a.ret)
        elif s == 11:
            if self.moved():
                if self.planned_fault() != 5:
                    i.co('carrier_datum', True, source='sensor')
                self.enter(12, 'datum check')
        elif s == 12:
            if i.co('carrier_datum'):
                if self.wafers:
                    self.next_wafer()
                else:
                    self.enter(0, 'cycle complete')
                    self.end_cycle('ok')
            elif self.since() > a.datum_grace:
                self.raise_fault(5)

    def operator(self, now):
        """Presses START when the cell is idle; restocks the yellow rack first (except
        before a planned fault 2, which needs an empty rack)."""
        a, i = self.a, self.img
        if self.step != 0 or self.fault_code or now < self.next_start or self.start_release:
            return
        if a.cycles and self.cycle >= a.cycles:
            if not self._finished:
                self._finished = True
                self.truth.write('all_cycles_done', cycles=self.cycle, completed=self.completed, faults=self.faults)
                i.log('all cycles done; holding idle (Ctrl+C to stop)')
            return
        self.cycle += 1
        self.disk = 0
        empty_start = self.faults_plan.get((self.cycle, 1)) == 2
        if not empty_start and not (i.co('yellow_l1') and i.co('yellow_l2')):
            for c in ('blue_l1', 'blue_l2', 'black_l1', 'black_l2'):
                i.co(c, False, source='operator')
            i.co('yellow_l1', True, source='operator')
            i.co('yellow_l2', True, source='operator')
            self.truth.write('operator_restock', cycle=self.cycle)
        if empty_start:
            for c in ('yellow_l1', 'yellow_l2'):
                i.co(c, False, source='operator')
        self.cycle_t0 = now
        self.truth.write('cycle_start', cycle=self.cycle)
        i.log(f'===== cycle {self.cycle}: START')
        i.co('start_cmd', True, source='operator')              # a 0.3 s button pulse
        self.start_release = now + 0.3
        self.start_req = True

    def run(self):
        a = self.a
        next_load = time.time() + a.load_interval
        self.img.log(f'stand-in Micro850 (sequencer) on {a.host}:{a.port}; run {a.run_id}; '
                     f'{"endless" if a.cycles == 0 else a.cycles} cycle(s); time scale {a.time_scale}; '
                     f'writes {"ACCEPTED" if a.allow_writes else "rejected"}')
        while True:
            time.sleep(a.tick)
            now = time.time()
            if now >= next_load:
                self.img.flush_load()
                next_load = now + a.load_interval
            self.operator(now)
            self.scan(now)
            if self._finished and a.exit_when_done:
                return

    def summary(self):
        return dict(cycles_started=self.cycle, cycles_completed=self.completed, faults=self.faults)


def parse_faults(a):
    """--fault CODE@CYCLE[.WAFER] (repeatable) and --fault-every N -> {(cycle, wafer): code}."""
    plan = {}
    for spec in a.fault or []:
        code, _, where = spec.partition('@')
        cyc, _, wafer = where.partition('.')
        plan[(int(cyc), int(wafer or 1))] = int(code)
    if a.fault_every:
        rotation = [1, 3, 4, 5]
        for k, cyc in enumerate(range(a.fault_every, 10000, a.fault_every)):
            plan.setdefault((cyc, 1), rotation[k % len(rotation)])
    for code in plan.values():
        if code not in FAULT_TEXT or code == 0:
            sys.exit(f'unknown fault code {code}; known: {sorted(c for c in FAULT_TEXT if c)}')
    return plan


# =============================================================== replay mode
REPLAY_HR = {'p6_cmd': 'pro600_cmd', 'p6_status': 'pro600_status', 'm1_cmd': 'm1_cmd', 'm1_status': 'm1_status',
             'laser_cmd': 'laser_cmd', 'laser_status': 'laser_status', 'step': 'step', 'vision': 'vision',
             'fault_code': 'fault_code', 'pass_count': 'pass_count', 'reject_count': 'reject_count'}
STATUS_BY_NAME = {v.lower(): k for k, v in STATUS_NAMES.items()}


def cell_value(text):
    """A Run_logger cell -> int, or None for 'no data'. Status words map to their codes."""
    t = (text or '').strip()
    if t == '':
        return None
    if t.lower() in STATUS_BY_NAME:
        return STATUS_BY_NAME[t.lower()]
    try:
        return int(float(t))
    except ValueError:
        return None


class Replayer:
    def __init__(self, a, truth):
        self.a = a
        self.truth = truth
        self.row = {}
        self.img = PlcImage(a, truth, self.ctx)
        self.rows = []
        for path in a.replay:
            with open(path, newline='', encoding='utf-8') as f:
                for r in csv.DictReader(f):
                    r['_file'] = Path(path).name
                    r['_t'] = datetime.fromisoformat(r['timestamp']).timestamp()
                    self.rows.append(r)
        if not self.rows:
            sys.exit('no rows in the replay file(s)')
        off, prev = 0.0, None
        for r in self.rows:                                     # compress logger pauses longer than --max-gap
            if prev is not None:
                off += min(max(r['_t'] - prev, 0.0), a.max_gap)
            r['_off'] = off
            prev = r['_t']
        self.step = 0
        self.loops = 0

    def ctx(self):
        return {'step': self.step, 'cycle': cell_value(self.row.get('run_no')),
                'disk': cell_value(self.row.get('disk_no')), 'row_ts': self.row.get('timestamp'),
                'file': self.row.get('_file')}

    def apply(self, r):
        self.row = r
        i = self.img
        step = cell_value(r.get('step'))
        if step is not None and step != self.step:
            self.truth.write('step', old=self.step, new=step, name=STEP_NAMES.get(step), row_ts=r['timestamp'])
            self.step = step
        for reg, col in REPLAY_HR.items():
            v = cell_value(r.get(col))
            if v is not None:
                i.hr(reg, v, source='replay')
        for coil in COIL:
            v = cell_value(r.get(coil))
            if v is not None:
                i.co(coil, bool(v), source='replay')

    def run(self):
        a = self.a
        span = self.rows[-1]['_off']
        self.img.log(f'stand-in Micro850 (REPLAY of {len(self.rows)} recorded rows, {span / 60:.1f} min of cell '
                     f'time at x{a.speed}) on {a.host}:{a.port}; run {a.run_id}')
        next_load = time.time() + a.load_interval
        while True:
            self.truth.write('replay_pass', loop=self.loops, files=[Path(p).name for p in a.replay])
            t0 = time.monotonic()
            for r in self.rows:
                due = t0 + r['_off'] / a.speed
                while True:
                    now = time.monotonic()
                    if time.time() >= next_load:
                        self.img.flush_load()
                        next_load = time.time() + a.load_interval
                    if now >= due:
                        break
                    time.sleep(min(a.tick, due - now))
                self.apply(r)
            self.loops += 1
            if not a.loop:
                self.truth.write('all_cycles_done', replay_rows=len(self.rows))
                self.img.log('replay finished; holding the last values (Ctrl+C to stop)')
                if a.exit_when_done:
                    return
                while True:
                    time.sleep(1)

    def summary(self):
        return dict(replay_rows=len(self.rows), loops=self.loops)


# =============================================================== main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1', help='bind address; 127.0.0.1 keeps it off every real network')
    ap.add_argument('--port', type=int, default=5020, help='502 is the real PLC port; 5020 avoids clashing with it')
    ap.add_argument('--run-id', default=None, help='name of this run; default = UTC start time + mode')
    ap.add_argument('--truth-log', default=None, help='JSONL ground-truth path; default runs/<run-id>/truth.jsonl')
    ap.add_argument('--exit-when-done', action='store_true', help='exit after --cycles / the replay instead of holding')
    ap.add_argument('--tick', type=float, default=0.005, help='s between PLC scans')
    ap.add_argument('--load-interval', type=float, default=10.0, help='s between Modbus request-count records')
    ap.add_argument('--allow-writes', action='store_true', help='accept Modbus writes (still logged); default rejects')
    ap.add_argument('--quiet', action='store_true', help='no per-change console output (the truth log is unaffected)')

    g = ap.add_argument_group('sequencer mode')
    g.add_argument('--cycles', type=int, default=0, help='STARTs to run (two wafers each); 0 = forever')
    g.add_argument('--start-delay', type=float, default=3.0, help='s before the first START')
    g.add_argument('--cycle-gap', type=float, default=10.0, help='s between cycles (operator restocks, presses START)')
    g.add_argument('--time-scale', type=float, default=1.0,
                   help='multiply motion/idle times (0.1 = 10x faster); handshake dwells are unchanged')
    g.add_argument('--bridge-latency', type=float, default=0.15,
                   help="s a bridge takes to notice a Cmd change: how long 'done' stays visible")
    g.add_argument('--fault', action='append', metavar='CODE@CYCLE[.WAFER]',
                   help='inject a fault: 1 bridge 99 (M1), 2 rack empty at START, 3 disk not in carrier, '
                        '4 vision no tape, 5 carrier did not return; e.g. --fault 3@2 --fault 4@5.2')
    g.add_argument('--drop', action='append', metavar='CYCLE[.WAFER]',
                   help='the Pro 600 drops this wafer back into the carrier; the PLC still counts it (repeatable)')
    g.add_argument('--fault-every', type=int, default=0, help='inject faults 1, 3, 4, 5 in turn every Nth cycle')
    g.add_argument('--fault-hold', type=float, default=8.0, help='s before the operator resets a fault; 0 = never')
    g.add_argument('--reject-rate', type=float, default=0.4, help='share of wafers the camera rejects (green tape)')
    g.add_argument('--seed', type=int, default=598, help='random seed for the camera results')
    for flag, val, txt in [('--m1-l1', 21.0, 'M1 pick and place, yellow level 1'),
                           ('--m1-l2', 30.0, 'M1 pick and place, yellow level 2'),
                           ('--m1-home', 5.0, 'any home job'),
                           ('--to-laser', 4.8, 'conveyor datum -> laser'), ('--laser', 4.9, 'laser pattern'),
                           ('--to-pick', 3.8, 'conveyor laser -> pick point'),
                           ('--p6', 22.0, 'Pro 600 sort to a rack'), ('--ret', 8.5, 'carrier return to datum'),
                           ('--home', 5.0, 'conveyor homing (first START after power-on)')]:
        g.add_argument(flag, type=float, default=val, help=f's, {txt} (measured on bench 1, same PLC program: {val})')
    g.add_argument('--vision', type=float, default=1.2, help='s for the camera vote (5 frames); not time-scaled')
    g.add_argument('--p6-blow', type=float, default=0.1, help='s Vac_Blow pulse; not time-scaled')
    g.add_argument('--ack', type=float, default=0.01,
                   help='s the acknowledge steps 2, 5, 10 last (1-2 PLC scans on the bench); not time-scaled')
    g.add_argument('--disk-grace', type=float, default=5.0, help='s step 2 waits for the wafer-in-carrier sensor')
    g.add_argument('--datum-grace', type=float, default=2.0, help='s step 12 waits for the datum sensor')

    r = ap.add_argument_group('replay mode')
    r.add_argument('--replay', nargs='+', metavar='CSV', help='recorded cell log(s) to play back, in order')
    r.add_argument('--speed', type=float, default=1.0, help='playback speed (4 = four times real time)')
    r.add_argument('--max-gap', type=float, default=5.0, help='s; longer pauses in the recording are shortened to this')
    r.add_argument('--loop', action='store_true', help='start again at the end')
    a = ap.parse_args()

    start_ns = time.time_ns()
    mode = 'replay' if a.replay else 'sim'
    if not a.run_id:
        a.run_id = datetime.fromtimestamp(start_ns / 1e9, tz=timezone.utc).strftime('%Y-%m-%dT%H%M%SZ') + f'-{mode}'
    if not a.truth_log:
        a.truth_log = str(ROOT / 'runs' / a.run_id / 'truth.jsonl')

    logging.getLogger('pymodbus').setLevel(logging.ERROR)
    truth = TruthLog(a.truth_log, a.run_id)
    args = dict(vars(a))
    try:                                                    # repo-relative: no home folder in published logs
        args['truth_log'] = Path(a.truth_log).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        pass
    truth.write('run_start', start_ns, mode=mode, args=args, pymodbus=pymodbus.__version__,
                python=platform.python_version(), pid=os.getpid(),
                register_map={'hr': HR, 'co': COIL},
                note='t_ns is the instant a value became visible to Modbus readers')

    cell = Replayer(a, truth) if a.replay else CellSim(a, truth)
    server = threading.Thread(target=StartTcpServer,
                              kwargs=dict(context=cell.img.device(), address=(a.host, a.port)), daemon=True)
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
        cell.img.flush_load()
        truth.write('run_end', reason=reason, duration_s=round((time.time_ns() - start_ns) / 1e9, 3), **cell.summary())
        truth.close()


if __name__ == '__main__':
    main()
