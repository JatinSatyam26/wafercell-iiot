# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The published bench-3 dataset, and the cloud SQL (views, KPIs, OEE, downtime Pareto) on that real data."""
import json
from datetime import datetime, timezone

import pytest

T_FROM = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)
T_TO = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)


def test_dataset_is_complete_schema_valid_and_one_edge(bench3_events, validator):
    assert [e['seq'] for e in bench3_events] == list(range(1, 181))
    assert {e['edge_id'] for e in bench3_events} == {'edge01'}
    for e in bench3_events:
        validator.validate(e)


def load(pg, events):
    from psycopg.types.json import Jsonb
    from cloud.cloud_ingest import INSERT_EVENT, parse_ts
    with pg.cursor() as cur:
        for p in events:
            cur.execute(INSERT_EVENT, {**p, 'ts_edge': parse_ts(p['ts_edge']), 'data': Jsonb(p['data']),
                                       'regs': Jsonb(p['regs']), 'coils': Jsonb(p['coils'])})


def kpi(pg, **kw):
    cur = pg.execute('SELECT * FROM cell.kpi(%s, %s, %s' + (', %s' if kw else '') + ')',
                     (T_FROM, T_TO, 'edge01', *kw.values()))
    return {d.name: num(v) for d, v in zip(cur.description, cur.fetchone())}


def num(v):
    from decimal import Decimal
    return float(v) if isinstance(v, Decimal) else v


def test_loading_twice_stores_each_event_once(pg, bench3_events):
    load(pg, bench3_events)
    load(pg, bench3_events)                     # a redelivery from the broker
    assert pg.execute('SELECT count(*), max(seq) - min(seq) + 1 FROM cell.events').fetchone() == (180, 180)


def test_cycles_and_wafers_views_on_real_data(pg, bench3_events):
    load(pg, bench3_events)
    ok = pg.execute("SELECT cycle_id, round(duration_s), wafers, passed, rejected FROM cell.cycles "
                    "WHERE result = 'ok' ORDER BY start_ts").fetchall()
    assert [(c[-5:], float(d), w, p, r) for c, d, w, p, r in ok] == [('c0006', 82.0, 2, 1, 1), ('c0010', 82.0, 2, 1, 1)]
    assert pg.execute("SELECT count(*) FROM cell.wafers WHERE verdict IS NOT NULL").fetchone()[0] == 4
    codes = dict(pg.execute('SELECT code, count(*) FROM cell.faults GROUP BY code').fetchall())
    assert codes == {1: 2, 3: 7, 5: 2, 6: 3}


def test_a_fault_never_spans_two_runs(pg, bench3_events):
    load(pg, bench3_events)
    rows = pg.execute('SELECT run_id, code, cleared, active_at_edge_start, spans_edge_restart, down_s '
                      'FROM cell.faults').fetchall()
    assert max(float(r[5]) for r in rows) < 3600     # the overnight gap is not counted as downtime
    # Nov 30's last fault 3 stayed latched overnight and was reset on Dec 1 after the edge started again:
    # one fault, not two, with only the observed time (0 s before the stop + 508.8 s after the start)
    spans = [r for r in rows if r[4]]
    assert [(r[0], r[1], round(float(r[5]), 1)) for r in spans] == [('bench3-2026-11-30', 3, 508.8)]
    assert all(r[2] for r in rows) and not any(r[3] for r in rows)


def test_oee_is_availability_times_performance_times_quality(pg, bench3_events):
    load(pg, bench3_events)
    k = kpi(pg)
    assert k['wafers_produced'] == 4 and k['wafers_passed'] == 2 and k['ideal_wafer_s'] == 41
    a = k['productive_s'] / (k['productive_s'] + k['down_s'])
    p = 41 * 4 / k['productive_s']
    assert k['oee_availability'] == pytest.approx(a, abs=1e-4)
    assert k['performance'] == pytest.approx(p, abs=1e-4)
    assert k['quality'] == pytest.approx(0.5)
    assert k['oee'] == pytest.approx(float(k['oee_availability'] * k['performance'] * k['quality']), abs=2e-4)
    assert 0 < k['oee'] < 1
    # the older availability (idle counts as available) is unchanged and still computed
    assert k['availability'] == pytest.approx(float(1 - k['down_s'] / k['known_s']), abs=1e-4)


def test_ideal_time_is_a_parameter(pg, bench3_events):
    load(pg, bench3_events)
    assert kpi(pg, ideal=82)['performance'] == pytest.approx(2 * float(kpi(pg)['performance']), abs=2e-4)


def test_downtime_pareto_on_real_data(pg, bench3_events):
    load(pg, bench3_events)
    cur = pg.execute('SELECT * FROM cell.fault_pareto(%s, %s)', (T_FROM, T_TO))
    rows = [{d.name: num(v) for d, v in zip(cur.description, r)} for r in cur.fetchall()]
    assert rows[0]['code'] == 3                                  # fault 3 cost the most time on Dec 1
    assert [r['down_s'] for r in rows] == sorted((r['down_s'] for r in rows), reverse=True)
    assert rows[-1]['cumulative_share'] == pytest.approx(1.0)
    assert sum(r['share'] for r in rows) == pytest.approx(1.0, abs=1e-3)
    for r in rows:
        assert r['wafers_lost_at_ideal_rate'] == pytest.approx(float(r['down_s']) / 41, abs=0.1)


def test_read_only_login_can_read_but_not_write(pg, bench3_events):
    load(pg, bench3_events)
    pg.execute('DROP ROLE IF EXISTS wafercell_test_ro')
    pg.execute('CREATE ROLE wafercell_test_ro')
    pg.execute('GRANT USAGE ON SCHEMA cell TO wafercell_test_ro')
    pg.execute('GRANT SELECT ON ALL TABLES IN SCHEMA cell TO wafercell_test_ro')
    pg.execute('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA cell TO wafercell_test_ro')
    psycopg = pytest.importorskip('psycopg')
    try:
        with pg.transaction():
            pg.execute('SET LOCAL ROLE wafercell_test_ro')
            assert pg.execute('SELECT count(*) FROM cell.fault_pareto(%s, %s)', (T_FROM, T_TO)).fetchone()[0] > 0
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                pg.execute('DELETE FROM cell.events')
    finally:
        pg.execute('RESET ROLE')
        pg.execute('REVOKE ALL ON ALL TABLES IN SCHEMA cell FROM wafercell_test_ro')
        pg.execute('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA cell FROM wafercell_test_ro')
        pg.execute('REVOKE USAGE ON SCHEMA cell FROM wafercell_test_ro')
        pg.execute('DROP ROLE wafercell_test_ro')


def test_deliveries_view_on_the_dec3_replay(pg, bench3_dec3_polls):
    from conftest import replay
    events = replay(bench3_dec3_polls, run_id='bench3-2026-12-03')
    for i, e in enumerate(events, 1):
        e['seq'] = i
    load(pg, events)
    rows = pg.execute("SELECT cycle_id, disk, target_rack, plc_verdict, fell_back FROM cell.deliveries "
                      "WHERE result = 'not_confirmed' ORDER BY decided_ts").fetchall()
    assert [(c[-5:], d, t, v, f) for c, d, t, v, f in rows] == [
        ('c0011', 2, 'black', 'reject (green)', True),
        ('c0012', 2, 'blue', 'pass (blue)', True),
        ('c0016', 2, 'black', 'reject (green)', True)]
    assert pg.execute("SELECT count(*) FROM cell.deliveries WHERE result = 'delivered'").fetchone()[0] == 14


# ---- 2026-12-03: the day's events as the edge sent them (data/bench3/2026-12-03/events.jsonl)

def test_dec3_dataset_is_complete_and_schema_valid(bench3_dec3_events, validator):
    ev = bench3_dec3_events
    assert [e['seq'] for e in ev] == list(range(192, 516))
    assert {(e['edge_id'], e['run_id']) for e in ev} == {('edge01', 'bench3-2026-12-03')}
    for e in ev:
        validator.validate(e)
    # the delivery check was added after the session: its 17 events say so
    deliveries = [e for e in ev if e['kind'] == 'delivery']
    assert len(deliveries) == 17 and all(e['data']['derived'].startswith('after the session') for e in deliveries)
    assert [e['seq'] for e in deliveries] == list(range(499, 516))


def test_dec3_events_are_the_replay_of_the_raw_polls(bench3_dec3_events, bench3_dec3_polls):
    """Every event derived from the PLC (cycles, wafers, inspections, faults, E10 states, deliveries) is exactly what
    the current derive.py makes of the raw polls committed in tests/fixtures, with the same register snapshot.
    Only edge_start (the live edge restarted three times) and image (from the camera) are not in the polls."""
    from collections import Counter
    from conftest import replay

    def key(e):
        d = {k: v for k, v in e['data'].items() if k != 'derived'}
        return (e['kind'], e['cycle_id'], e['disk'], e['ts_edge'][:23], e['step'], e['e10'],
                json.dumps(d, sort_keys=True), json.dumps(e['regs'], sort_keys=True), json.dumps(e['coils'], sort_keys=True))
    live = Counter(key(e) for e in bench3_dec3_events if e['kind'] not in ('edge_start', 'image'))
    again = Counter(key(e) for e in replay(bench3_dec3_polls, run_id='bench3-2026-12-03') if e['kind'] != 'edge_start')
    assert sum(live.values()) == 300 and live == again


def test_dec3_views_on_real_data(pg, bench3_events, bench3_dec3_events):
    load(pg, bench3_events)
    load(pg, bench3_dec3_events)
    # seq 181-191 were never published: the Dec 1 live edge numbered 191 events, the rederived Dec 1 file has 180
    assert pg.execute("SELECT events, min_seq, max_seq, missing_seqs FROM cell.ingest_status").fetchone() == (504, 1, 515, 11)
    run = ('bench3-2026-12-03',)
    res = dict(pg.execute('SELECT result, count(*) FROM cell.cycles WHERE run_id = %s GROUP BY result', run).fetchall())
    assert res == {'ok': 8, 'fault': 12}
    ok = pg.execute("SELECT round(min(duration_s), 1), round(max(duration_s), 1) FROM cell.cycles "
                    "WHERE run_id = %s AND result = 'ok'", run).fetchone()
    assert [float(x) for x in ok] == [81.9, 89.1]
    codes = dict(pg.execute('SELECT code, count(*) FROM cell.faults WHERE run_id = %s GROUP BY code', run).fetchall())
    assert codes == {2: 1, 3: 8, 4: 3, 6: 1}
    f4, total = pg.execute('SELECT sum(down_s) FILTER (WHERE code = 4), sum(down_s) FROM cell.faults WHERE run_id = %s',
                           run).fetchone()
    assert round(float(f4), 1) == 257.5 and round(float(total), 1) == 972.7      # false NO TAPE: 26 % of fault time
    assert dict(pg.execute('SELECT result, count(*) FROM cell.deliveries WHERE run_id = %s GROUP BY result',
                           run).fetchall()) == {'delivered': 14, 'not_confirmed': 3}
    assert pg.execute('SELECT count(*), count(*) FILTER (WHERE agree), count(*) FILTER (WHERE needs_review) '
                      'FROM cell.wafer_images WHERE run_id = %s', run).fetchone() == (20, 17, 3)


def test_e10_intervals_follow_time_not_seq(pg, bench3_events, bench3_dec3_events):
    """On 2026-12-03 seq order is not time order: each 'image' event carries its capture time, just before the
    inspection sent ahead of it, and the 17 'delivery' events (seq 499-515) were derived after the session and carry
    the times they describe. The E10 intervals must still tile time: none negative, none overlapping, and those events
    must not add time to any state (they only split an interval)."""
    load(pg, bench3_events)
    load(pg, bench3_dec3_events)
    assert pg.execute('SELECT count(*) FILTER (WHERE end_ts < start_ts), count(*) FILTER (WHERE end_ts > nxt) '
                      'FROM (SELECT *, lead(start_ts) OVER (PARTITION BY edge_id ORDER BY start_ts, seq) AS nxt '
                      '      FROM cell.e10_intervals) i').fetchone() == (0, 0)
    for run_id, total, span in pg.execute(
            'SELECT run_id, sum(EXTRACT(EPOCH FROM end_ts - start_ts)), EXTRACT(EPOCH FROM max(end_ts) - min(start_ts)) '
            'FROM cell.e10_intervals GROUP BY run_id').fetchall():
        assert float(total) == pytest.approx(float(span), abs=1e-3), run_id
    t = (datetime(2026, 12, 3, tzinfo=timezone.utc), datetime(2026, 12, 4, 12, tzinfo=timezone.utc))
    sql = 'SELECT productive_s, standby_s, down_s, unknown_s FROM cell.kpi(%s, %s)'
    with_all = [float(x) for x in pg.execute(sql, t).fetchone()]
    assert with_all[0] == 1043.2 and with_all[2] == 972.7        # Neon, still in seq order, said 20,049 s productive
    pg.execute("DELETE FROM cell.events WHERE kind IN ('delivery', 'image')")
    assert [float(x) for x in pg.execute(sql, t).fetchone()] == with_all
