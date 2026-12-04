#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Add the delivery-check results to a bench run that was recorded before the edge had the check.

    python tools/backfill_deliveries.py --raw runs/bench3/2026-12-03/raw_changes.jsonl --run-id bench3-2026-12-03
    python edge/edge_node.py --edge-id edge01 --drain-only --broker azure     # publish them

The raw log (every poll in which a value changed, written live by the edge) is replayed through the current
Deriver, and ONLY its 'delivery' events are appended to the edge's own outbox, so they get the next seq numbers
and travel the normal path (outbox -> Azure IoT Hub -> ingest -> Neon). Nothing already stored is changed.

Each event keeps the time and the PLC snapshot of the poll it was derived from, and is labelled
data.derived = 'after the session ...', so it can never be mistaken for a live result.
Before adding anything, the replay must reproduce the run's live cycle, wafer, inspection and fault events
exactly (--check-db): if it does not, the delivery results would rest on different cycles, and nothing is added.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import jsonschema                                     # noqa: E402

from edge.edge_node import Outbox, load_env           # noqa: E402
from wafercell.config import PREFIX                   # noqa: E402
from wafercell.derive import Deriver                  # noqa: E402

CHECK_KINDS = ('cycle_start', 'cycle_end', 'wafer_start', 'inspection', 'fault', 'fault_cleared')


def replay(raw, edge_id, run_id):
    d = Deriver(edge_id, run_id, 'modbus_poll', 100.0)
    events = []
    for line in Path(raw).read_text(encoding='utf-8').splitlines():
        if line.strip():
            r = json.loads(line)
            events += d.update(r['t_recv'], r['hr'], r['co'])
    return events


def key(kind, cycle_id, disk, ts, data):
    return kind, cycle_id or '', '' if disk is None else int(disk), ts[:23], json.dumps(data, sort_keys=True)


def matches_db(events, edge_id, run_id, url):
    import psycopg
    mine = {key(e['kind'], e['cycle_id'], e['disk'], e['ts_edge'], e['data']) for e in events if e['kind'] in CHECK_KINDS}
    with psycopg.connect(url) as c:
        rows = c.execute("SELECT kind, cycle_id, disk, to_char(ts_edge AT TIME ZONE 'UTC', "
                         "'YYYY-MM-DD\"T\"HH24:MI:SS.MS'), data FROM cell.events "
                         "WHERE edge_id = %s AND run_id = %s AND kind = ANY(%s)",
                         (edge_id, run_id, list(CHECK_KINDS))).fetchall()
        done = c.execute("SELECT count(*) FROM cell.events WHERE edge_id = %s AND run_id = %s AND kind = 'delivery'",
                         (edge_id, run_id)).fetchone()[0]
    stored = {key(*r) for r in rows}
    return mine == stored, len(mine), len(stored), done


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--raw', required=True)
    ap.add_argument('--run-id', required=True)
    ap.add_argument('--edge-id', default='edge01')
    ap.add_argument('--outbox', default=None, help='default runs/edge/<edge-id>/outbox.sqlite (the live one)')
    ap.add_argument('--check-db', default='NEON_MCP_URL', help='.env key of a read-only database URL')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    events = replay(a.raw, a.edge_id, a.run_id)
    url = load_env(ROOT / '.env').get(a.check_db)
    if not url:
        sys.exit(f'{a.check_db} not in .env: cannot check the replay against the stored run')
    same, n_mine, n_db, done = matches_db(events, a.edge_id, a.run_id, url)
    print(f'replay vs stored {a.run_id}: {n_mine} vs {n_db} cycle/wafer/inspection/fault events, identical = {same}')
    if not same:
        sys.exit('the replay does not reproduce the stored run: nothing added')
    if done:
        sys.exit(f'{done} delivery events are already stored for {a.run_id}: nothing added')

    deliveries = [e for e in events if e['kind'] == 'delivery']
    for e in deliveries:
        e['data']['derived'] = ('after the session, by tools/backfill_deliveries.py from the raw log: '
                                'the live edge had no delivery check yet')
    for e in deliveries:
        x = e['data']
        print(f"  {e['cycle_id']} wafer {e['disk']}  {x['target']:5s} rack  {x['result']}"
              f"{'  (fell back)' if x['fell_back'] else ''}")
    if a.dry_run:
        print(f'dry run: {len(deliveries)} delivery events not added')
        return
    schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
    box = Outbox(a.outbox or ROOT / 'runs' / 'edge' / a.edge_id / 'outbox.sqlite', a.edge_id,
                 jsonschema.Draft202012Validator(schema))
    box.add(deliveries, f'{PREFIX}/plc/events')
    print(f'added {len(deliveries)} delivery events, seq {deliveries[0]["seq"]}-{deliveries[-1]["seq"]}; '
          f'outbox {box.stats()}. Publish with: edge_node.py --edge-id {a.edge_id} --drain-only')
    box.close()


if __name__ == '__main__':
    main()
