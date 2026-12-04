# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The Grafana dashboard (tools/setup_grafana.py): layout, read-only queries, and every panel's SQL on real data."""
import json
import re
import sys
from datetime import datetime, timezone

from conftest import ROOT

sys.path.insert(0, str(ROOT / 'tools'))
from setup_grafana import dashboard  # noqa: E402

DEC3 = (datetime(2026, 12, 3, 20, 40, tzinfo=timezone.utc), datetime(2026, 12, 3, 22, 50, tzinfo=timezone.utc))


def sqls(d):
    return [(p['id'], t['rawSql']) for p in d['panels'] for t in p['targets']]


def test_committed_json_is_what_the_script_builds():
    committed = json.loads((ROOT / 'grafana' / 'wafercell_dashboard.json').read_text(encoding='utf-8'))
    assert committed == json.loads(json.dumps(dashboard()))


def test_panels_do_not_overlap_and_ids_are_unique():
    d = dashboard()
    assert len({p['id'] for p in d['panels']}) == len(d['panels'])
    taken = {}
    for p in d['panels']:
        g = p['gridPos']
        assert g['x'] + g['w'] <= 24
        for x in range(g['x'], g['x'] + g['w']):
            for y in range(g['y'], g['y'] + g['h']):
                assert (x, y) not in taken, (p['id'], taken[(x, y)])
                taken[(x, y)] = p['id']


def test_every_query_is_one_read_only_select_on_the_cell_schema_for_the_chosen_edge():
    for pid, s in sqls(dashboard()):
        assert s.lstrip().upper().startswith('SELECT') and ';' not in s, pid
        assert not re.search(r'\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|GRANT|TRUNCATE|COPY)\b', s, re.I), pid
        assert re.findall(r'\bFROM\s+(\w+)\.', s, re.I) and set(re.findall(r'\bFROM\s+(\w+)\.', s, re.I)) == {'cell'}, pid
        assert "'$edge'" in s, pid


def run(pg, s, t_from, t_to):
    s = s.replace('%', '%%').replace('$__timeFrom()', '%(f)s').replace('$__timeTo()', '%(t)s').replace('$edge', 'edge01')
    s = re.sub(r'\$__timeFilter\((\w+)\)', r'\1 BETWEEN %(f)s AND %(t)s', s)
    return pg.execute(s, {'f': t_from, 't': t_to}).fetchall()


def test_every_panel_runs_on_the_real_events_and_the_new_panels_show_dec3(pg, bench3_events, bench3_dec3_events):
    from test_data_and_sql import load
    load(pg, bench3_events)
    load(pg, bench3_dec3_events)
    d = dashboard()
    out = {pid: run(pg, s, *DEC3) for pid, s in sqls(d)}
    assert all(out.values())                                     # every panel has data in the default range
    assert d['time'] == {'from': '2026-12-03T20:40:00.000Z', 'to': '2026-12-03T22:50:00.000Z'}
    assert float(out[15][0][0]) == 0.1627                         # OEE
    assert [float(x[0]) for x in (out[16][0], out[17][0], out[18][0])] == [0.5175, 0.786, 0.4]
    assert out[19] == [(3,)] and out[20] == [(3,)]                # sorts not confirmed, images to review
    assert [r[0] for r in out[22]] == [3, 4, 6, 2]                 # Pareto, largest first
    assert float(out[22][0][4]) == 57.6
    assert len(out[23]) == 20 and len(out[24]) == 17
