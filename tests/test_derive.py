# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The edge's event logic, replayed on real bench-3 polls and on small hand-made cases."""
from conftest import replay

from wafercell.derive import Deriver, e10_state, skipped_between


def cycles(events):
    return [(e['cycle_id'][-5:], e['data']['result'], e['data']['wafers'], e['data']['passed'], e['data']['rejected'])
            for e in events if e['kind'] == 'cycle_end']


def test_replay_of_real_bench3_polls_gives_the_cycles_seen_at_the_bench(bench3_polls):
    events = replay(bench3_polls)
    # c0001: the edge joins while fault 3 is active, so that partial cycle must end as a fault (fixed bug)
    assert cycles(events) == [
        ('c0001', 'fault', 0, 0, 0),
        ('c0002', 'ok', 2, 1, 1),        # 15:23 MST: pass -> blue, reject -> black
        ('c0003', 'fault', 1, 0, 0),     # fault 3 x 3
        ('c0004', 'fault', 1, 0, 0),
        ('c0005', 'fault', 1, 0, 0),
        ('c0006', 'ok', 2, 1, 1),        # 15:40 MST, the cycle on the phone video
    ]
    ok = [e['data']['duration_s'] for e in events if e['kind'] == 'cycle_end' and e['data']['result'] == 'ok']
    assert [round(x) for x in ok] == [82, 82]


def test_real_replay_verdicts_and_rack_levels(bench3_polls):
    events = replay(bench3_polls)
    verdicts = [(e['cycle_id'][-5:], e['data']['result_name']) for e in events if e['kind'] == 'inspection']
    assert verdicts == [('c0002', 'pass (blue)'), ('c0002', 'reject (green)'),
                        ('c0006', 'pass (blue)'), ('c0006', 'reject (green)')]
    levels = [e['data']['yellow_level'] for e in events if e['kind'] == 'wafer_start' and e['cycle_id'].endswith('c0006')]
    assert levels == [1, 2]                  # the second wafer was picked while the carrier was away
    faults = [e['data']['code'] for e in events if e['kind'] == 'fault']
    assert faults == [3, 3, 3]


def test_real_replay_events_are_schema_valid_and_carry_their_snapshot(bench3_polls, validator):
    for i, ev in enumerate(replay(bench3_polls), 1):
        ev['seq'] = i
        validator.validate(ev)
        assert ev['regs'] and ev['coils']    # every event keeps the PLC values it was derived from


def test_skipped_steps_are_inferred_from_the_program_order():
    assert skipped_between(1, 6) == [2]
    assert skipped_between(11, 1) == [12]
    assert skipped_between(6, 7) == []
    assert skipped_between(6, 42) == []      # not a step of the program: nothing is inferred


def test_e10_states():
    assert e10_state({'fault_code': 3, 'step': 2}) == 'UNSCHEDULED_DOWN'
    assert e10_state({'fault_code': 0, 'step': 0}) == 'STANDBY'
    assert e10_state({'fault_code': 0, 'step': 6}) == 'PRODUCTIVE'
    assert e10_state({'fault_code': 0, 'step': 6}, online=False) == 'UNKNOWN'


def snap(step=0, fault=0, vision=0, m1_cmd=0, passed=0, rejected=0):
    hr = {'p6_cmd': 0, 'p6_status': 0, 'm1_cmd': m1_cmd, 'm1_status': 0, 'step': step, 'm1_state': 0, 'p6_state': 0,
          'vision': vision, 'fault_code': fault, 'pass_count': passed, 'reject_count': rejected, 'heartbeat': 0}
    return hr, {'estop_ok': 1}


def test_homing_alone_is_not_a_cycle():
    d = Deriver('e', 'r')
    out = []
    for t, s in enumerate([snap(0), snap(90), snap(0)]):
        out += d.update(t, *s)
    assert not [e for e in out if e['kind'] in ('cycle_start', 'cycle_end')]


def test_vision_register_change_outside_a_cycle_is_not_an_inspection():
    d = Deriver('e', 'r')
    out = d.update(0, *snap(0)) + d.update(1, *snap(0, vision=1))     # e.g. a PLC download restores the register
    assert not [e for e in out if e['kind'] == 'inspection']


def test_counters_that_go_back_are_reported_not_subtracted():
    d = Deriver('e', 'r')
    out = []
    for t, s in enumerate([snap(0, passed=27, rejected=20), snap(1, passed=27, rejected=20),
                           snap(0, passed=0, rejected=0)]):          # a program download reset the counters
        out += d.update(t, *s)
    end = [e for e in out if e['kind'] == 'cycle_end'][0]['data']
    assert end['counters_reset'] is True and end['passed'] is None and end['rejected'] is None


def test_a_restarted_edge_continues_the_cycle_numbers():
    d = Deriver('e', 'run', cycle_no_start=4)
    out = d.update(0, *snap(0)) + d.update(1, *snap(1))
    assert [e['cycle_id'] for e in out if e['kind'] == 'cycle_start'] == ['run-c0005']
