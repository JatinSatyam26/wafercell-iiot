#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Read-only MCP server: lets an AI assistant (Claude Desktop, Claude Code, any MCP client) answer
questions about the wafer cell from the cloud database, e.g. "why did cycle 7 fault?" or
"what was the availability on Dec 1?".

    python assistant/mcp_server.py            # stdio transport; the client starts it

Read-only by configuration, three times over:
  1. it connects as the database login mcp_ro (NEON_MCP_URL in .env): SELECT on schema cell only,
     default_transaction_read_only = on (tools/setup_cloud_db.py creates it);
  2. every query runs in a READ ONLY transaction with a statement timeout;
  3. there is no tool that writes anything, and run_select accepts one SELECT/WITH statement only.
It never talks to the PLC or the robots: the only data it can reach is what the edge already
published. There is no actuation path through it.
"""
import json
import re
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg                                          # noqa: E402
from mcp.server.mcpserver import Image, MCPServer       # noqa: E402
from mcp.types import ToolAnnotations                   # noqa: E402
from psycopg.rows import dict_row                       # noqa: E402

from wafercell.config import db_url, load_env           # noqa: E402

RO = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
MAX_ROWS = 200
FAULT_HELP = {   # the bench-3 PLC program's fault codes (by Alonso Preciado Martinez; see docs/cell_modbus_map.md)
    1: 'a device bridge reported status 99', 2: 'yellow rack empty when a wafer was needed',
    3: 'wafer not detected in the carrier after the M1 Pro placed it (5 s grace)',
    4: 'vision found no tape', 5: 'carrier did not return to the datum',
    6: 'M1 Pro did not report done in time', 7: 'M1 Pro status did not return to 0 after a job',
    8: 'Pro 600 did not report done in time', 9: 'Pro 600 status did not return to 0 after a job',
    10: 'vision bridge did not write a result in time', 11: 'conveyor move or homing did not finish in time',
    12: 'device not ready when a job was due', 13: 'E-stop opened during a cycle',
    14: 'a device went from busy back to idle without reporting done',
    15: 'carrier not empty when the M1 Pro was about to place',
}

mcp = MCPServer(
    name='wafercell',
    instructions=(
        'Read-only access to the wafer-handling cell (bench 3) as recorded by the IIoT edge node: cycles, wafers, '
        'faults, machine states and KPIs. Timestamps are UTC; the bench is in Arizona (UTC-7). Each event keeps the '
        'full PLC register/coil snapshot it was derived from (regs, coils), so answers can be checked against raw '
        'values. Nothing here can move or change the cell.'),
)


def _plain(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def query(sql, params=()):
    with psycopg.connect(db_url('neon-mcp'), connect_timeout=20, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute('SET TRANSACTION READ ONLY')
            conn.execute("SET LOCAL statement_timeout = '15s'")
            rows = conn.execute(sql, params).fetchmany(MAX_ROWS)
    return [{k: _plain(v) for k, v in r.items()} for r in rows]


@mcp.tool(annotations=RO)
def cell_overview() -> dict:
    """Where the data comes from and what it holds: runs, event counts, cycle results, the last known PLC state."""
    return {
        'runs': query("SELECT run_id, count(*) AS events, min(ts_edge) AS first_ts, max(ts_edge) AS last_ts "
                      "FROM cell.events GROUP BY run_id ORDER BY first_ts"),
        'cycles_by_result': query('SELECT result, count(*) AS n, round(avg(duration_s), 1) AS mean_s '
                                  'FROM cell.cycles GROUP BY result ORDER BY result'),
        'latest_state': query('SELECT * FROM cell.latest_state'),
        'ingest': query('SELECT * FROM cell.ingest_status'),
    }


@mcp.tool(annotations=RO)
def list_cycles(run_id: str | None = None, result: str | None = None, limit: int = 50) -> list[dict]:
    """Cycles (one START), newest first. result: 'ok', 'fault' or 'incomplete'. run_id e.g. 'bench3-2026-12-01'."""
    return query('SELECT cycle_id, start_ts, end_ts, duration_s, result, wafers, passed, rejected, partial '
                 'FROM cell.cycles WHERE (%(r)s::text IS NULL OR run_id = %(r)s) '
                 'AND (%(res)s::text IS NULL OR result = %(res)s) ORDER BY start_ts DESC LIMIT %(n)s',
                 {'r': run_id, 'res': result, 'n': max(1, min(limit, MAX_ROWS))})


@mcp.tool(annotations=RO)
def cycle_timeline(cycle_id: str) -> dict:
    """Every event of one cycle in time order, with the time spent in each step, the faults and the vision verdicts.
    Use it to explain what happened in a cycle and why it faulted."""
    evs = query("SELECT seq, ts_edge, kind, step, step_name, e10, disk, data, "
                "regs->>'m1_cmd' AS m1_cmd, regs->>'m1_status' AS m1_status, regs->>'p6_cmd' AS p6_cmd, "
                "regs->>'p6_status' AS p6_status, coils->>'disk_in_carrier' AS disk_in_carrier, "
                "coils->>'carrier_datum' AS carrier_datum "
                "FROM cell.events WHERE cycle_id = %s ORDER BY ts_edge, seq", (cycle_id,))
    if not evs:
        return {'error': f'no events for cycle {cycle_id!r}; list_cycles shows the ids'}
    for a, b in zip(evs, evs[1:]):
        a['s_until_next_event'] = round((datetime.fromisoformat(b['ts_edge']) -
                                         datetime.fromisoformat(a['ts_edge'])).total_seconds(), 3)
    faults = query('SELECT code, text, at_step, at_step_name, station, start_ts, cleared_ts, down_s '
                   'FROM cell.faults WHERE cycle_id = %s ORDER BY start_ts, seq', (cycle_id,))
    for f in faults:
        f['meaning'] = FAULT_HELP.get(f['code'])
    return {'cycle': query('SELECT * FROM cell.cycles WHERE cycle_id = %s', (cycle_id,)),
            'faults': faults, 'events': evs}


@mcp.tool(annotations=RO)
def list_faults(t_from: str | None = None, t_to: str | None = None, code: int | None = None) -> list[dict]:
    """Faults with their code, meaning, the step they happened in, and how long the cell was down.
    t_from/t_to: ISO timestamps (UTC if no offset is given)."""
    rows = query('SELECT cycle_id, seq, code, text, at_step, at_step_name, station, start_ts, cleared_ts, down_s '
                 'FROM cell.faults WHERE (%(f)s::timestamptz IS NULL OR start_ts >= %(f)s) '
                 'AND (%(t)s::timestamptz IS NULL OR start_ts < %(t)s) AND (%(c)s::int IS NULL OR code = %(c)s) '
                 'ORDER BY start_ts', {'f': t_from, 't': t_to, 'c': code})
    for r in rows:
        r['meaning'] = FAULT_HELP.get(r['code'])
    return rows


@mcp.tool(annotations=RO)
def kpi(t_from: str, t_to: str, edge_id: str = 'edge01', ideal_wafer_s: float = 41.0) -> list[dict]:
    """KPIs over a time window: availability, utilization, faults, MTBF/MTTR, cycles ok/faulted, mean cycle time,
    pass/reject counts, pass ratio, wafers per hour, and OEE (ISO 22400-2: oee_availability x performance x
    quality). ideal_wafer_s is the ideal time per wafer used for performance (default 41.0 s: half of the
    fastest complete two-wafer cycle measured on bench 3); say which value you used. Computed in the database
    by cell.kpi() from SEMI E10-style states."""
    return query('SELECT * FROM cell.kpi(%s::timestamptz, %s::timestamptz, %s, %s::numeric)', (t_from, t_to, edge_id, ideal_wafer_s))


@mcp.tool(annotations=RO)
def fault_pareto(t_from: str, t_to: str, edge_id: str = 'edge01', ideal_wafer_s: float = 41.0) -> list[dict]:
    """Downtime per fault code over a window, largest first: count, downtime (fault to reset, observed time
    only), share and cumulative share of all downtime, mean downtime, and wafers lost at the ideal rate (an
    estimate: downtime / ideal_wafer_s). Answers "which fault should be fixed first?". It shows how much time
    each fault cost, not why it happened."""
    rows = query('SELECT * FROM cell.fault_pareto(%s::timestamptz, %s::timestamptz, %s, %s::numeric)', (t_from, t_to, edge_id, ideal_wafer_s))
    for r in rows:
        r['meaning'] = FAULT_HELP.get(r['code'])
    return rows


@mcp.tool(annotations=RO)
def list_wafers(run_id: str | None = None) -> list[dict]:
    """Each wafer: which yellow-rack level it came from and the camera's verdict (pass = blue rack, reject = black)."""
    return query('SELECT cycle_id, disk, start_ts, yellow_level, inspected_ts, vision_result, verdict '
                 'FROM cell.wafers WHERE (%(r)s::text IS NULL OR run_id = %(r)s) ORDER BY start_ts', {'r': run_id})


@mcp.tool(annotations=RO)
def wafer_images(run_id: str | None = None, needs_review: bool | None = None) -> list[dict]:
    """Wafers that have a camera image: the PLC's verdict (the cell's colour check) next to the edge AI's answer
    (an Isaac-Sim-trained model), whether they agree, the AI's confidence, and needs_review (they disagree, or
    the AI is below 0.80). Use show_wafer_image to look at one."""
    return query('SELECT cycle_id, disk, captured_ts, yellow_level, plc_verdict, ai_label, ai_confidence, agree, '
                 'needs_review, blob, sha256, ai_model, ai_model_sha256 FROM cell.wafer_images '
                 'WHERE (%(r)s::text IS NULL OR run_id = %(r)s) AND (%(n)s::boolean IS NULL OR needs_review = %(n)s) '
                 'ORDER BY captured_ts', {'r': run_id, 'n': needs_review})


@mcp.tool(annotations=RO)
def deliveries(run_id: str | None = None, result: str | None = None) -> dict:
    """Did each sorted wafer actually reach its rack? The PLC counts a wafer as sorted when the Pro 600 reports
    done; the edge checks the rack sensors. result: delivered, not_confirmed (the rack never saw it: a silent
    failure the PLC counted as good) or cant_verify (rack already occupied, fault or PLC lost). fell_back = the
    carrier sensor saw the wafer again after the pick (evidence, not a verdict). Returns the rows and a count
    per result."""
    rows = query('SELECT cycle_id, disk, decided_ts, plc_verdict, target_rack, result, reason, rack_sensor, after_s, '
                 'fell_back, fell_back_s FROM cell.deliveries '
                 'WHERE (%(r)s::text IS NULL OR run_id = %(r)s) AND (%(x)s::text IS NULL OR result = %(x)s) '
                 'ORDER BY decided_ts', {'r': run_id, 'x': result})
    counts = {}
    for r in rows:
        counts[r['result']] = counts.get(r['result'], 0) + 1
    return {'counts': counts, 'rows': rows}


@mcp.tool(annotations=RO, structured_output=False)
def show_wafer_image(cycle_id: str, disk: int = 1) -> list:
    """The camera image of one wafer at the inspection stop, with its record. The image is fetched from the
    private Azure container with a read-only link, and its SHA-256 is checked against the hash the edge
    computed when it took the picture (verified = true means it is byte for byte the edge's image)."""
    rows = query('SELECT * FROM cell.wafer_images WHERE cycle_id = %s AND disk = %s', (cycle_id, disk))
    if not rows:
        return [json.dumps({'error': f'no image for {cycle_id} wafer {disk}; wafer_images lists them'})]
    rec = {k: rows[0][k] for k in ('cycle_id', 'disk', 'captured_ts', 'plc_verdict', 'ai_label', 'ai_confidence',
                                   'agree', 'needs_review', 'blob', 'sha256')}
    env = load_env()
    base, sas = env.get('AZURE_IMG_BASE'), env.get('AZURE_IMG_READ_SAS')
    if not (base and sas and rec['blob']):
        return [json.dumps({**rec, 'error': 'image store not configured here (AZURE_IMG_BASE / AZURE_IMG_READ_SAS)'})]
    import hashlib
    import urllib.request
    try:
        with urllib.request.urlopen(f"{base}/{rec['blob']}?{sas.lstrip('?')}", timeout=20) as r:
            jpg = r.read()
    except Exception as e:
        return [json.dumps({**rec, 'error': f'image not available yet ({type(e).__name__}); '
                                            'the edge uploads it as soon as it can'})]
    rec['verified'] = hashlib.sha256(jpg).hexdigest() == rec['sha256']
    return [json.dumps(rec), Image(data=jpg, format='jpeg')]


SELECT_ONLY = re.compile(r'^\s*(select|with)\b', re.I)


@mcp.tool(annotations=RO)
def run_select(sql: str) -> list[dict]:
    """One read-only SELECT (or WITH ... SELECT) on schema cell, for questions the other tools do not cover.
    Tables/views: cell.events, cell.cycles, cell.wafers, cell.faults, cell.e10_intervals, cell.latest_state,
    cell.ingest_status, cell.edge_status, cell.wafer_images; functions cell.kpi(from, to, edge, ideal_wafer_s) and
    cell.fault_pareto(from, to, edge, ideal_wafer_s). At most 200 rows."""
    s = sql.strip().rstrip(';')
    if not SELECT_ONLY.match(s) or ';' in s:
        return [{'error': 'only a single SELECT or WITH statement is accepted'}]
    try:
        return query(s)
    except psycopg.Error as e:
        return [{'error': str(e).strip()[:500]}]


if __name__ == '__main__':
    mcp.run('stdio')
