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
