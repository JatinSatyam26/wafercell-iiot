# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The delivery check: did each sorted wafer reach its rack? Replayed on the real polls of 2026-12-03, where the
operator watched every sort, and on hand-made cases for the results the bench did not produce."""
from conftest import replay

from wafercell.derive import Deriver

# What the operator saw on 2026-12-03 for the sorts they reported (operator_notes.md).
OPERATOR = {
    ('c0011', 2): 'not_confirmed',   # green fell back into the carrier
    ('c0012', 2): 'not_confirmed',   # blue not delivered
    ('c0016', 1): 'delivered',
    ('c0016', 2): 'not_confirmed',   # green caught on the carrier's curved edge
    ('c0020', 1): 'delivered',
    ('c0020', 2): 'delivered',       # caught for 2.8 s, then lifted and delivered
}


def deliveries(events):
    return {(e['cycle_id'][-5:], e['disk']): e['data'] for e in events if e['kind'] == 'delivery'}


def test_real_replay_matches_what_the_operator_saw(bench3_dec3_polls):
    d = deliveries(replay(bench3_dec3_polls, run_id='bench3-2026-12-03'))
    for key, expected in OPERATOR.items():
        assert d[key]['result'] == expected, key
    # every other sort of the day reached its rack
    assert {k for k, v in d.items() if v['result'] != 'delivered'} == {('c0011', 2), ('c0012', 2), ('c0016', 2)}
    assert len(d) == 17


def test_real_replay_the_plc_counted_the_dropped_wafers_as_sorted(bench3_dec3_polls):
    events = replay(bench3_dec3_polls, run_id='bench3-2026-12-03')
    ends = {e['cycle_id'][-5:]: e['data'] for e in events if e['kind'] == 'cycle_end'}
    for c in ('c0011', 'c0012', 'c0016'):
        assert ends[c]['result'] == 'ok' and ends[c]['passed'] == 1 and ends[c]['rejected'] == 1


def test_fall_back_is_evidence_not_a_verdict(bench3_dec3_polls):
    d = deliveries(replay(bench3_dec3_polls, run_id='bench3-2026-12-03'))
    assert all(d[k]['fell_back'] for k in [('c0011', 2), ('c0012', 2), ('c0016', 2)])
    assert d[('c0020', 2)]['fell_back'] and d[('c0020', 2)]['result'] == 'delivered'
    assert d[('c0020', 2)]['rack_sensor'] == 'black_l1'
    # a 0.2 s flicker of the carrier sensor on a clean pick is not a fall-back
    assert not d[('c0006', 2)]['fell_back'] and not d[('c0008', 1)]['fell_back']


def test_dec1_replay_both_complete_cycles_delivered(bench3_polls):
    d = deliveries(replay(bench3_polls))
    assert {k: v['result'] for k, v in d.items()} == {('c0002', 1): 'delivered', ('c0002', 2): 'delivered',
                                                       ('c0006', 1): 'delivered', ('c0006', 2): 'delivered'}


def test_delivery_events_are_schema_valid(bench3_dec3_polls, validator):
    events = [e for e in replay(bench3_dec3_polls) if e['kind'] == 'delivery']
    for i, ev in enumerate(events, 1):
        ev['seq'] = i
        validator.validate(ev)
        assert ev['cycle_id'] and ev['disk'] in (1, 2)


# ---- hand-made cases
def snap(t, step, p6_cmd=0, fault=0, vision=0, **coils):
    hr = {'p6_cmd': p6_cmd, 'p6_status': 0, 'm1_cmd': 0, 'm1_status': 0, 'step': step, 'm1_state': 0, 'p6_state': 0,
          'vision': vision, 'fault_code': fault, 'pass_count': 0, 'reject_count': 0, 'heartbeat': t}
    co = {'estop_ok': 1, 'disk_in_carrier': 1, 'vac_on': 0, 'blue_l1': 0, 'blue_l2': 0, 'black_l1': 0, 'black_l2': 0}
    co.update(coils)
    return t * 1_000_000_000, hr, co


def run(snaps):
    d = Deriver('e', 'r')
    out = []
    for t, hr, co in snaps:
        out += d.update(t, hr, co)
    return out, d


def sort_to_blue(**rack):
    """A pass sorted to the blue rack: pick at t=3, carrier back to load at t=10, nothing more."""
    return [snap(0, 0), snap(1, 1), snap(2, 6), snap(3, 7, vision=1),
            snap(4, 8, p6_cmd=1, vision=1, **rack), snap(5, 8, p6_cmd=1, vision=1, vac_on=1, **rack),
            snap(6, 8, p6_cmd=1, vision=1, vac_on=1, disk_in_carrier=0, **rack),
            snap(8, 11, p6_cmd=1, vision=1, disk_in_carrier=0, **rack)]


def test_rack_sensor_switching_on_is_a_delivery():
    s = sort_to_blue()
    s.append(snap(9, 11, p6_cmd=1, vision=1, disk_in_carrier=0, blue_l1=1))
    out, _ = run(s)
    [d] = [e for e in out if e['kind'] == 'delivery']
    assert d['data']['result'] == 'delivered' and d['data']['rack_sensor'] == 'blue_l1'


def test_no_rack_sensor_is_not_confirmed_after_the_grace_time():
    s = sort_to_blue() + [snap(10, 1, disk_in_carrier=0), snap(12, 1, disk_in_carrier=0)]
    out, _ = run(s)
    assert not [e for e in out if e['kind'] == 'delivery']          # still inside the grace time
    out2, _ = run(s + [snap(13, 1, disk_in_carrier=0)])
    [d] = [e for e in out2 if e['kind'] == 'delivery']
    assert d['data']['result'] == 'not_confirmed' and d['cycle_id'] == 'r-c0001' and d['disk'] == 1


def test_second_wafer_for_the_same_rack_is_checked_on_the_free_level():
    # both wafers of a cycle passed: level 1 already holds wafer 1, so wafer 2 must show on level 2
    tail = [snap(10, 1, disk_in_carrier=0, blue_l1=1), snap(13, 1, disk_in_carrier=0, blue_l1=1)]
    out, _ = run(sort_to_blue(blue_l1=1) + tail)
    [d] = [e for e in out if e['kind'] == 'delivery']
    assert d['data']['result'] == 'not_confirmed'           # found by the simulator with --drop (2026-12-03)
    s = sort_to_blue(blue_l1=1) + [snap(9, 11, p6_cmd=1, vision=1, disk_in_carrier=0, blue_l1=1, blue_l2=1)]
    out, _ = run(s)
    [d] = [e for e in out if e['kind'] == 'delivery']
    assert d['data']['result'] == 'delivered' and d['data']['rack_sensor'] == 'blue_l2'


def test_full_rack_cannot_be_verified():
    full = {'blue_l1': 1, 'blue_l2': 1}
    s = sort_to_blue(**full) + [snap(10, 1, disk_in_carrier=0, **full), snap(13, 1, disk_in_carrier=0, **full)]
    out, _ = run(s)
    [d] = [e for e in out if e['kind'] == 'delivery']
    assert d['data']['result'] == 'cant_verify' and 'every level' in d['data']['reason']


def test_fault_or_lost_plc_during_the_sort_cannot_be_verified():
    out, _ = run(sort_to_blue() + [snap(9, 11, p6_cmd=1, fault=8, disk_in_carrier=0)])
    [d] = [e for e in out if e['kind'] == 'delivery']
    assert d['data']['result'] == 'cant_verify' and 'fault 8' in d['data']['reason']
    out, der = run(sort_to_blue())
    lost = der.source_lost(9_000_000_000, 'timeout')
    assert [e['kind'] for e in lost] == ['delivery', 'source_lost']
    assert lost[0]['data']['result'] == 'cant_verify'


def test_a_fault_in_the_next_cycle_does_not_hide_a_missing_wafer():
    s = sort_to_blue() + [snap(10, 1, disk_in_carrier=0), snap(11, 1, fault=2, disk_in_carrier=0),
                          snap(13, 1, fault=2, disk_in_carrier=0)]
    out, _ = run(s)
    [d] = [e for e in out if e['kind'] == 'delivery']
    assert d['data']['result'] == 'not_confirmed'
