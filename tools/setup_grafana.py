#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Create (or update) the Grafana Cloud data source and dashboard for the wafer cell.

    python tools/setup_grafana.py                 # uses GRAFANA_STACK_URL, GRAFANA_SA_TOKEN, NEON_GRAFANA_URL
    python tools/setup_grafana.py --json-only     # only write grafana/wafercell_dashboard.json

The data source logs in to Neon as grafana_ro (SELECT on schema cell only, read-only transactions), so
the dashboard can show the cell but cannot change anything. All numbers come from the views and the
cell.kpi() function in sql/cloud_schema.sql: Grafana only draws them.
Idempotent: fixed uids, so running it again updates the same data source and dashboard.
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from wafercell.config import db_url, load_env  # noqa: E402

DS_UID, DASH_UID = 'wafercell-neon', 'wafercell-cell'
DS = {'type': 'grafana-postgresql-datasource', 'uid': DS_UID}
EDGE = "edge_id = '$edge'"
STEPS = {0: ('idle', 'transparent'), 90: ('homing', 'purple'), 1: ('M1 loading', 'yellow'),
         2: ('wafer check', 'orange'), 3: ('to laser', 'super-light-blue'), 4: ('laser', 'super-light-blue'),
         5: ('laser done', 'super-light-blue'), 6: ('to pick point', 'light-blue'), 7: ('vision', 'dark-purple'),
         8: ('Pro 600 -> blue', 'blue'), 9: ('Pro 600 -> black', 'dark-blue'), 10: ('Pro 600 done', 'blue'),
         11: ('return', 'light-green'), 12: ('check home', 'green')}
STEP_MAP = [{'type': 'value', 'options': {f'{k} {n}': {'color': c, 'index': i}
                                          for i, (k, (n, c)) in enumerate(STEPS.items())}}]
STEP_TEXT = 'CASE step ' + ' '.join(f"WHEN {k} THEN '{k} {n}'" for k, (n, _) in STEPS.items()) + " ELSE 'step ' || step END"
STATE_COLORS = {'PRODUCTIVE': 'green', 'STANDBY': 'blue', 'UNSCHEDULED_DOWN': 'red', 'UNKNOWN': 'gray'}


def q(sql, fmt='table', ref='A'):
    return {'refId': ref, 'datasource': DS, 'editorMode': 'code', 'format': fmt, 'rawQuery': True, 'rawSql': sql}


def stat(pid, title, column, x, unit='none', decimals=None, color='text', desc=''):
    p = {'id': pid, 'type': 'stat', 'title': title, 'description': desc, 'datasource': DS,
         'gridPos': {'x': x, 'y': 0, 'w': 4, 'h': 4},
         'targets': [q(f"SELECT {column} FROM cell.kpi($__timeFrom()::timestamptz, $__timeTo()::timestamptz, '$edge')")],
         'fieldConfig': {'defaults': {'unit': unit, 'color': {'mode': 'fixed', 'fixedColor': color},
                                      'noValue': '-'}, 'overrides': []},
         'options': {'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False},
                     'colorMode': 'value', 'graphMode': 'none', 'textMode': 'value', 'justifyMode': 'center'}}
    if decimals is not None:
        p['fieldConfig']['defaults']['decimals'] = decimals
    if unit == 'string':                                   # a text value: show the field itself
        p['options']['reduceOptions'] = {'calcs': ['lastNotNull'], 'fields': '/.*/', 'values': False}
    return p


def timeline(pid, title, sql, y, h, mappings, desc=''):
    return {'id': pid, 'type': 'state-timeline', 'title': title, 'description': desc, 'datasource': DS,
            'gridPos': {'x': 0, 'y': y, 'w': 24, 'h': h}, 'targets': [q(sql, 'time_series')],
            'fieldConfig': {'defaults': {'color': {'mode': 'thresholds'}, 'mappings': mappings,
                                         'custom': {'fillOpacity': 80, 'lineWidth': 0}}, 'overrides': []},
            'options': {'showValue': 'auto', 'mergeValues': True, 'rowHeight': 0.8,
                        'legend': {'showLegend': False, 'displayMode': 'list', 'placement': 'bottom'},
                        'tooltip': {'mode': 'single'}}}


def table(pid, title, sql, x, y, w, h, desc='', overrides=None):
    return {'id': pid, 'type': 'table', 'title': title, 'description': desc, 'datasource': DS,
            'gridPos': {'x': x, 'y': y, 'w': w, 'h': h}, 'targets': [q(sql)],
            'fieldConfig': {'defaults': {'custom': {'align': 'auto', 'cellOptions': {'type': 'auto'}}},
                            'overrides': overrides or []},
            'options': {'showHeader': True, 'cellHeight': 'sm', 'footer': {'show': False}}}


def barchart(pid, title, sql, x, y, w, h, desc='', stacking='normal', unit='none', colors=None, horizontal=False):
    ov = [{'matcher': {'id': 'byName', 'options': n},
           'properties': [{'id': 'color', 'value': {'mode': 'fixed', 'fixedColor': c}}]} for n, c in (colors or {}).items()]
    return {'id': pid, 'type': 'barchart', 'title': title, 'description': desc, 'datasource': DS,
            'gridPos': {'x': x, 'y': y, 'w': w, 'h': h}, 'targets': [q(sql)],
            'fieldConfig': {'defaults': {'unit': unit, 'min': 0, 'color': {'mode': 'palette-classic'},
                                         'custom': {'fillOpacity': 85, 'lineWidth': 0}}, 'overrides': ov},
            'options': {'stacking': stacking, 'orientation': 'horizontal' if horizontal else 'vertical',
                        'showValue': 'auto', 'barWidth': 0.7, 'xTickLabelRotation': 0 if horizontal else -45, 'legend': {'showLegend': True, 'displayMode': 'list',
                                                               'placement': 'bottom'}, 'tooltip': {'mode': 'multi'}}}


def text_map(colors):
    return [{'type': 'value', 'options': {k: {'color': c, 'index': i} for i, (k, c) in enumerate(colors.items())}}]


def result_colors():
    return [{'matcher': {'id': 'byName', 'options': 'result'},
             'properties': [{'id': 'custom.cellOptions', 'value': {'type': 'color-text'}},
                            {'id': 'mappings', 'value': text_map({'ok': 'green', 'fault': 'red', 'incomplete': 'gray'})}]},
            {'matcher': {'id': 'byName', 'options': 'verdict'},
             'properties': [{'id': 'custom.cellOptions', 'value': {'type': 'color-text'}},
                            {'id': 'mappings', 'value': text_map({'pass (blue)': 'blue', 'reject (green)': 'green',
                                                                  'NO TAPE': 'red'})}]}]


def dashboard():
    panels = [
        stat(1, 'Availability', 'availability', 0, 'percentunit', 1, 'green',
             'Time not in a fault / time the PLC was answering (SEMI E10-style states from the edge events)'),
        stat(2, 'Cycles OK', 'cycles_ok', 4, color='green'),
        stat(3, 'Cycles faulted', 'cycles_faulted', 8, color='red'),
        stat(4, 'Mean OK cycle', 'mean_cycle_s', 12, 'suffix: s', 1, 'text', 'Mean duration of complete cycles (one START)'),
        stat(5, 'Wafers passed / rejected', "wafers_passed || ' / ' || wafers_rejected", 16, 'string',
             desc='Camera verdicts: pass -> blue rack, reject -> black rack'),
        stat(6, 'MTTR', 'mttr_s', 20, 'suffix: s', 0, 'orange', 'Mean time from a fault to its reset'),
        timeline(7, 'Machine state (SEMI E10)',
                 f"SELECT start_ts AS time, e10 AS state FROM cell.e10_intervals WHERE {EDGE} "
                 "AND end_ts >= $__timeFrom() AND start_ts <= $__timeTo() ORDER BY start_ts",
                 4, 4, text_map(STATE_COLORS)),
        timeline(8, 'Cell step (from the PLC step register)',
                 f"SELECT ts_edge AS time, {STEP_TEXT} AS step FROM cell.events "
                 f"WHERE {EDGE} AND kind IN ('state', 'edge_start') AND $__timeFilter(ts_edge) ORDER BY ts_edge",
                 8, 5, STEP_MAP, 'Each step change the edge saw; steps shorter than the 100 ms poll are inferred, not drawn'),
        barchart(9, 'Cycle duration',
                 "SELECT right(cycle_id, 5) AS cycle, CASE WHEN result = 'ok' THEN duration_s END AS \"ok (s)\", "
                 "CASE WHEN result = 'fault' THEN duration_s END AS \"fault (s)\" FROM cell.cycles "
                 f"WHERE {EDGE} AND $__timeFilter(start_ts) AND result <> 'incomplete' ORDER BY start_ts",
                 0, 13, 12, 8, 'One bar per START, start to back at idle', unit='suffix: s',
                 colors={'ok (s)': 'green', 'fault (s)': 'red'}),
        barchart(10, 'Faults by code',
                 "SELECT code || ' ' || text AS fault, count(*) AS faults FROM cell.faults "
                 f"WHERE {EDGE} AND $__timeFilter(start_ts) GROUP BY code, text ORDER BY code",
                 12, 13, 12, 8, 'Fault codes of the PLC program (the cell team\'s)', stacking='none',
                 colors={'faults': 'red'}, horizontal=True),
        table(11, 'Cycles',
              "SELECT start_ts AS start, cycle_id, result, duration_s AS \"duration (s)\", wafers, passed, rejected "
              f"FROM cell.cycles WHERE {EDGE} AND $__timeFilter(start_ts) ORDER BY start_ts DESC",
              0, 21, 12, 9, overrides=result_colors()),
        table(12, 'Faults',
              "SELECT start_ts AS time, cycle_id, code, text, at_step_name AS \"at step\", down_s AS \"down (s)\" "
              f"FROM cell.faults WHERE {EDGE} AND $__timeFilter(start_ts) ORDER BY start_ts DESC",
              12, 21, 12, 9),
        table(13, 'Wafers',
              "SELECT start_ts AS loaded, cycle_id, disk, yellow_level AS \"yellow level\", verdict "
              f"FROM cell.wafers WHERE {EDGE} AND $__timeFilter(start_ts) ORDER BY start_ts DESC",
              0, 30, 12, 8, overrides=result_colors()),
        table(14, 'Pipeline health (edge -> cloud)',
              f"SELECT events, min_seq, max_seq, missing_seqs AS \"missing seq\", last_ingested, "
              f"latency_p50_s AS \"latency p50 (s)\", latency_p95_s AS \"latency p95 (s)\" "
              f"FROM cell.ingest_status WHERE {EDGE}",
              12, 30, 12, 8, 'Every event has a per-edge sequence number: a gap would show here as missing seq'),
    ]
    return {
        'uid': DASH_UID, 'title': 'Wafer cell - bench 3', 'tags': ['wafercell', 'iiot'], 'timezone': 'browser',
        'editable': True, 'schemaVersion': 41, 'refresh': '10s',
        'time': {'from': '2026-12-01T21:00:00.000Z', 'to': '2026-12-01T23:00:00.000Z'},
        'description': 'Wafer-handling cell, bench 3: events from the read-only edge node, stored in Neon PostgreSQL.',
        'templating': {'list': [{
            'name': 'edge', 'label': 'Edge', 'type': 'query', 'datasource': DS, 'refresh': 1,
            'query': 'SELECT DISTINCT edge_id FROM cell.events ORDER BY 1',
            'definition': 'SELECT DISTINCT edge_id FROM cell.events ORDER BY 1',
            'current': {'text': 'edge01', 'value': 'edge01'}, 'includeAll': False, 'multi': False}]},
        'panels': panels,
    }


def api(base, token, method, path, body=None):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--json-only', action='store_true')
    a = ap.parse_args()
    dash = dashboard()
    out = ROOT / 'grafana' / 'wafercell_dashboard.json'
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dash, indent=2) + '\n', encoding='utf-8')
    print(f'dashboard JSON -> {out.relative_to(ROOT)}')
    if a.json_only:
        return

    env = load_env()
    base, token = env.get('GRAFANA_STACK_URL', '').rstrip('/'), env.get('GRAFANA_SA_TOKEN', '')
    if not base or '<' in base or not token:
        sys.exit('GRAFANA_STACK_URL / GRAFANA_SA_TOKEN missing in .env (tools/set_secret.py GRAFANA_SA_TOKEN)')
    u = urlparse(db_url('neon-grafana', env))
    ds = {'uid': DS_UID, 'name': 'wafercell-neon', 'type': DS['type'], 'access': 'proxy',
          'url': f'{u.hostname}:{u.port or 5432}', 'user': unquote(u.username),
          'jsonData': {'database': u.path.lstrip('/'), 'sslmode': parse_qs(u.query).get('sslmode', ['require'])[0],
                       'postgresVersion': 1700, 'timescaledb': False, 'maxOpenConns': 5, 'connMaxLifetime': 14400},
          'secureJsonData': {'password': unquote(u.password)}}
    code, r = api(base, token, 'GET', f'/api/datasources/uid/{DS_UID}')
    code, r = (api(base, token, 'PUT', f'/api/datasources/uid/{DS_UID}', ds) if code == 200
               else api(base, token, 'POST', '/api/datasources', ds))
    print(f'data source {DS_UID}: HTTP {code} {r.get("message", "")}')
    code, r = api(base, token, 'POST', '/api/ds/query', {
        'queries': [{**q('SELECT count(*) AS n FROM cell.events'), 'intervalMs': 1000, 'maxDataPoints': 10}],
        'from': 'now-1h', 'to': 'now'})
    frames = r.get('results', {}).get('A', {}).get('frames', [])
    n = frames[0]['data']['values'][0][0] if frames else None
    print(f'test query through Grafana: HTTP {code}, cell.events rows = {n} {r.get("results", {}).get("A", {}).get("error", "")}')
    code, r = api(base, token, 'POST', '/api/dashboards/db', {'dashboard': dash, 'overwrite': True,
                                                              'message': 'tools/setup_grafana.py'})
    print(f'dashboard: HTTP {code} {base}{r.get("url", "")} {r.get("message", "")}')


if __name__ == '__main__':
    main()
