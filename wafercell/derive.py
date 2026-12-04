# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Edge analytics: turn successive PLC snapshots into a few meaningful events.

A poll reads 11 registers and 17 coils; at 10 polls a second that is ~280
values a second. Deriver.update() compares each snapshot with the previous
one and emits only what changed in a way that matters: a step change, the
start and end of a cycle (one START, two wafers), each wafer, the camera's
verdict, a fault and its clearing, and loss/return of the PLC itself. Every
event carries the full register/coil snapshot it was derived from, so the
cloud never has to trust the edge's interpretation.

Steps shorter than the polling period (the one-scan acknowledge steps 2, 5,
10 and the datum check 12) are often never seen. The program's step order is
known (docs/cell_modbus_map.md), so a jump such as 1 -> 3 is recorded with
inferred_skipped = [2]; nothing is invented, the inference is labelled.

Delivery check. The PLC counts a wafer as sorted when the Pro 600 reports its job done; nothing in the program
checks that the wafer reached the rack. On 2026-12-03 the Pro 600 dropped three wafers back into the carrier
and the PLC still counted all three. So for each sort (step 8 -> blue rack, step 9 -> black rack) the edge
watches sensors it already reads and reports one 'delivery' event:
    delivered       a sensor of the target rack switched on during the sort (the main check)
    not_confirmed   no target-rack sensor switched on by DELIVERY_GRACE_S after the sort ended
    cant_verify     every level of the target rack was already occupied, a fault interrupted the sort, or
                    the PLC was lost (a second wafer for the same rack is checked on the free level)
Supporting evidence, never a verdict on its own: fell_back, the carrier sensor seeing the wafer again more than
FALL_BACK_MIN_S after the Pro 600 lifted it (a wafer can catch on the carrier's edge and still be delivered).
The carrier sensor alone cannot decide it: it also reads 0 once the carrier drives away.

SEMI E10-style state, from what Modbus shows:
    PRODUCTIVE        a cycle is running (step 1-12 or homing 90), no fault
    STANDBY           step 0, no fault
    UNSCHEDULED_DOWN  Fault_Code != 0
    UNKNOWN           the PLC is not answering
"""
from collections import deque
from datetime import datetime, timezone

from .cellmap import FAULT, FAULT_TEXT, STEP_NAMES, VISION_NAMES

SCHEMA = 'wafercell.event.v1'
# step order of both programs: bench 3 goes 2 -> 6 and 8/9 -> 11 (no laser, no step 10)
NEXT_STEPS = {0: (1, 90), 90: (1, 0), 1: (2,), 2: (3, 6), 3: (4,), 4: (5,), 5: (6,), 6: (7,), 7: (8, 9),
              8: (10, 11), 9: (10, 11), 10: (11,), 11: (12,), 12: (1, 0)}
STATIONS = {'m1pro': 'm1_status', 'pro600': 'p6_status', 'laser': 'laser_status'}
SORT_TARGETS = {8: ('blue', ('blue_l1', 'blue_l2')), 9: ('black', ('black_l1', 'black_l2'))}
DELIVERY_GRACE_S = 3.0      # a wafer can slide into the rack ~2 s after the Pro 600 releases it (seen 2026-12-03)
FALL_BACK_MIN_S = 0.5       # the carrier sensor flickers for ~0.2 s on a clean pick; a fall-back came 1.5 s later


def utc_iso_ms(t_ns):
    return datetime.fromtimestamp(t_ns / 1e9, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def skipped_between(a, b):
    """Shortest path a -> b through the program's step order; the steps strictly between."""
    if a is None or b is None or b in NEXT_STEPS.get(a, ()):
        return []
    seen, queue = {a: None}, deque([a])
    while queue:
        s = queue.popleft()
        for n in NEXT_STEPS.get(s, ()):
            if n not in seen:
                seen[n] = s
                if n == b:
                    path, cur = [], seen[b]
                    while cur != a:
                        path.append(cur)
                        cur = seen[cur]
                    return list(reversed(path))
                queue.append(n)
    return []                                   # not reachable in the program: a reset or a restart


def e10_state(hr, online=True):
    if not online or hr is None:
        return 'UNKNOWN'
    if hr['fault_code']:
        return 'UNSCHEDULED_DOWN'
    return 'STANDBY' if hr['step'] == 0 else 'PRODUCTIVE'


class Deriver:
    def __init__(self, edge_id, run_id, ts_source='modbus_poll', poll_ms=None, cycle_no_start=0):
        self.edge_id, self.run_id, self.ts_source, self.poll_ms = edge_id, run_id, ts_source, poll_ms
        self.prev = None                         # (hr, co) of the last good snapshot
        self.online = None
        self.cycle_no = cycle_no_start           # an edge restarted with the same run_id continues the numbering
        self.pending_pick = None                 # yellow level of the last M1 pick not yet loaded in the carrier
        self.cycle_id = None
        self.cycle_t0 = None
        self.cycle_faulted = False
        self.cycle_counts0 = (0, 0)
        self.disk = 0
        self.fault_t0 = None
        self.sort = None                         # the Pro 600 sort being checked (see the delivery check above)

    # ---- helpers
    def _event(self, kind, t_ns, hr, co, **data):
        return {'schema': SCHEMA, 'edge_id': self.edge_id, 'seq': None, 'run_id': self.run_id, 'kind': kind,
                'ts_edge': utc_iso_ms(t_ns), 'ts_source': self.ts_source, 'cycle_id': self.cycle_id,
                'disk': self.disk if self.cycle_id else None,
                'step': hr['step'] if hr else None,
                'step_name': STEP_NAMES.get(hr['step'], f'step {hr["step"]}') if hr else None,
                'e10': e10_state(hr, self.online is not False and hr is not None),
                'regs': dict(hr) if hr else {}, 'coils': dict(co) if co else {}, 'data': data,
                'poll_ms': self.poll_ms}

    def _start_cycle(self, t_ns, hr, partial=False):
        self.cycle_no += 1
        self.cycle_id = f'{self.run_id}-c{self.cycle_no:04d}'
        self.cycle_t0, self.cycle_faulted, self.disk = t_ns, False, 0
        self.cycle_counts0 = (hr['pass_count'], hr['reject_count'])
        return self._event('cycle_start', t_ns, hr, self._co, cycle_no=self.cycle_no, partial=partial)

    # ---- delivery check
    def _sort_begin(self, t_ns, hr, co, step):
        target, sensors = SORT_TARGETS[step]
        self.sort = {'t0': t_ns, 'cycle_id': self.cycle_id, 'disk': self.disk, 'target': target, 'sensors': sensors,
                     'p6_cmd': hr['p6_cmd'], 'verdict': hr['vision'], 'before': {k: co.get(k, 0) for k in sensors},
                     'picking': False, 'left_t': None, 'back_t': None, 'fell_back_s': 0.0, 'end_t': None}

    def _sort_event(self, t_ns, hr, co, result, reason=None, sensor=None):
        s, self.sort = self.sort, None
        if s['back_t'] is not None:
            s['fell_back_s'] += (t_ns - s['back_t']) / 1e9
        ev = self._event('delivery', t_ns, hr, co, result=result, reason=reason, target=s['target'],
                         p6_cmd=s['p6_cmd'], vision_result=s['verdict'], rack_sensor=sensor,
                         after_s=round((t_ns - s['t0']) / 1e9, 3), sensors_before=s['before'],
                         fell_back=s['fell_back_s'] > 0, fell_back_s=round(s['fell_back_s'], 1))
        ev['cycle_id'], ev['disk'] = s['cycle_id'], s['disk']
        return ev

    def _sort_update(self, t_ns, hr, co, p_co):
        s = self.sort
        if hr['fault_code'] and s['end_t'] is None:     # a fault in the next cycle, during the grace time, does not
            return [self._sort_event(t_ns, hr, co, 'cant_verify',          # hide a missing wafer
                                     reason=f'fault {hr["fault_code"]} during the sort')]
        rose = [k for k in s['sensors'] if co.get(k) == 1 and p_co.get(k) == 0]
        if rose:
            return [self._sort_event(t_ns, hr, co, 'delivered', sensor=rose[0])]
        # evidence: the wafer seen in the carrier again after the Pro 600 lifted it
        carrier = co.get('disk_in_carrier')
        if co.get('vac_on') == 1 and hr['step'] in (8, 9):
            s['picking'] = True
        if s['picking'] and hr['step'] in (8, 9):
            if carrier == 0 and p_co.get('disk_in_carrier') == 1 and s['left_t'] is None:
                s['left_t'] = t_ns
            elif carrier == 1 and p_co.get('disk_in_carrier') == 0 and s['left_t'] is not None \
                    and (t_ns - s['left_t']) / 1e9 >= FALL_BACK_MIN_S and s['back_t'] is None:
                s['back_t'] = t_ns
        if s['back_t'] is not None and carrier == 0:
            s['fell_back_s'] += (t_ns - s['back_t']) / 1e9
            s['back_t'] = None
        if s['end_t'] is None and hr['step'] in (0, 1):
            s['end_t'] = t_ns
        if s['end_t'] is not None and (t_ns - s['end_t']) / 1e9 >= DELIVERY_GRACE_S:
            if all(v == 1 for v in s['before'].values()):   # every level occupied: a new wafer cannot show
                return [self._sort_event(t_ns, hr, co, 'cant_verify', reason='every level of the target rack was '
                                                                             'already occupied')]
            return [self._sort_event(t_ns, hr, co, 'not_confirmed',
                                     reason='no target-rack sensor switched on')]
        return []

    # ---- the public API
    def source_lost(self, t_ns, error):
        if self.online is False:
            return []
        self.online = False
        hr, co = self.prev if self.prev else (None, None)
        out = []
        if self.sort:
            out.append(self._sort_event(t_ns, hr, co, 'cant_verify', reason='PLC connection lost during the sort'))
        ev = self._event('source_lost', t_ns, hr, co, error=str(error)[:200])
        ev['e10'] = 'UNKNOWN'
        return out + [ev]

    def update(self, t_ns, hr, co):
        """New good snapshot -> list of events (seq not yet assigned)."""
        self._co = co
        out = []
        if self.prev is None:                    # first contact: report where the cell is
            self.online = True
            self.prev = (hr, co)
            out.append(self._event('edge_start', t_ns, hr, co, note='first snapshot after edge start'))
            if hr['step'] != 0:
                out.append(self._start_cycle(t_ns, hr, partial=True))
            if hr['fault_code']:
                self.fault_t0 = t_ns
                self.cycle_faulted = True        # joined a cycle that was already faulted: it cannot end 'ok'
            return out
        if self.online is False:
            self.online = True
            out.append(self._event('source_restored', t_ns, hr, co))
        p_hr, p_co = self.prev
        self.prev = (hr, co)

        # fault raised / cleared
        if hr['fault_code'] and not p_hr['fault_code']:
            self.fault_t0, self.cycle_faulted = t_ns, True
            stations = [s for s, reg in STATIONS.items() if hr.get(reg) == FAULT]
            out.append(self._event('fault', t_ns, hr, co, code=hr['fault_code'],
                                   text=FAULT_TEXT.get(hr['fault_code'], 'unknown fault'),
                                   station=stations[0] if stations else None, at_step=hr['step']))
        elif p_hr['fault_code'] and not hr['fault_code']:
            down = round((t_ns - self.fault_t0) / 1e9, 3) if self.fault_t0 else None
            out.append(self._event('fault_cleared', t_ns, hr, co, code=p_hr['fault_code'], down_s=down))
            self.fault_t0 = None

        # the M1 picks the next wafer while the carrier is away, so remember the level until it is loaded
        if hr['m1_cmd'] in (1, 3) and hr['m1_cmd'] != p_hr['m1_cmd']:
            self.pending_pick = 1 if hr['m1_cmd'] == 1 else 2

        # step change
        a, b = p_hr['step'], hr['step']
        if a != b:
            if b == 1 and not self.cycle_id:            # a cycle starts at the first load step (homing alone
                out.append(self._start_cycle(t_ns, hr))     # via HOME CONVEYOR, 0 -> 90 -> 0, is not a cycle)
            reset = bool(p_hr['fault_code']) and b == 0      # FAULT RESET sends the PLC to step 0
            out.append(self._event('state', t_ns, hr, co, from_step=a, to_step=b,
                                   from_name=STEP_NAMES.get(a), to_name=STEP_NAMES.get(b),
                                   inferred_skipped=[] if reset else skipped_between(a, b),
                                   via_fault_reset=reset))
            if b == 1:
                self.disk += 1
                level, self.pending_pick = self.pending_pick, None
                out.append(self._event('wafer_start', t_ns, hr, co, yellow_level=level))
            if b == 0 and a != 0 and self.cycle_id:
                dur = round((t_ns - self.cycle_t0) / 1e9, 3) if self.cycle_t0 else None
                dp, dr = hr['pass_count'] - self.cycle_counts0[0], hr['reject_count'] - self.cycle_counts0[1]
                reset = dp < 0 or dr < 0                     # the PLC's counters went back (a program download)
                out.append(self._event('cycle_end', t_ns, hr, co,
                                       result='fault' if self.cycle_faulted else 'ok', duration_s=dur,
                                       wafers=self.disk, passed=None if reset else dp,
                                       rejected=None if reset else dr, counters_reset=reset))
                self.cycle_id, self.cycle_t0, self.disk = None, None, 0

        # delivery check of the Pro 600 sort
        if self.sort:
            out += self._sort_update(t_ns, hr, co, p_co)
        if a != b and b in SORT_TARGETS and self.cycle_id and not hr['fault_code']:
            if self.sort:                        # a new sort before the last one was decided
                out.append(self._sort_event(t_ns, hr, co, 'cant_verify', reason='the next sort began first'))
            self._sort_begin(t_ns, hr, co, b)

        # the camera's verdict (only inside a cycle: a download or a manual write outside one is not an inspection)
        if hr['vision'] != p_hr['vision'] and hr['vision'] in (1, 2, 3) and self.cycle_id:
            out.append(self._event('inspection', t_ns, hr, co, result=hr['vision'],
                                   result_name=VISION_NAMES.get(hr['vision'])))
        return out
