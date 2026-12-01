#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Rebuild a run's events from what the edge actually read, with the current Deriver.

    python tools/rederive.py --raw runs/bench3/2026-12-01/raw_changes.jsonl --run-id bench3-2026-12-01 \
        --out runs/bench3/2026-12-01/events.sqlite

Inputs, both written live at the bench by edge_node.py:
  --raw     every poll in which a register or coil changed (t_recv = the poll's receive time, ns)
  --outbox  the live outbox; only its source_lost events are taken from it, because a failed poll
            leaves no line in the raw log. Their timestamps are the original ones.
Nothing is invented: each event is derived from a snapshot that was read from the PLC, at the time
it was read. The output is a fresh outbox (same table, same JSON schema) with its own seq, so the
live outbox stays untouched as the original record.

Why: the live outbox of the first bench sessions holds events from older Deriver versions
(homing-only STARTs counted as cycles, cycle ids reused after an edge restart, an inspection event
for a register restored by a PLC download). Replaying the raw log fixes the record without editing it.
"""
import argparse
import json
from datetime import datetime, timezone
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import jsonschema                                     # noqa: E402

from edge.edge_node import Outbox                     # noqa: E402
from wafercell.derive import Deriver                  # noqa: E402


def link_losses(outbox_path, run_id):
    """(t_ns, error) of every source_lost the live edge recorded for this run."""
    if not outbox_path or not Path(outbox_path).exists():
        return []
    db = sqlite3.connect(f'file:{outbox_path}?mode=ro', uri=True)
    rows = db.execute("SELECT payload FROM outbox WHERE kind = 'source_lost' AND json_extract(payload, '$.run_id') = ?",
                      (run_id,)).fetchall()
    db.close()
    out = []
    for (p,) in rows:
        ev = json.loads(p)
        t = datetime.strptime(ev['ts_edge'], '%Y-%m-%dT%H:%M:%S.%fZ').replace(tzinfo=timezone.utc)
        out.append((int(t.timestamp() * 1e9), ev['data'].get('error', 'lost')))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--raw', required=True)
    ap.add_argument('--run-id', required=True)
    ap.add_argument('--edge-id', default='edge01')
    ap.add_argument('--outbox', default=str(ROOT / 'runs' / 'edge' / 'edge01' / 'outbox.sqlite'),
                    help='live outbox to take source_lost events from (read-only)')
    ap.add_argument('--out', required=True, help='new outbox file; must not exist')
    ap.add_argument('--poll-ms', type=float, default=100.0)
    a = ap.parse_args()
    if Path(a.out).exists():
        sys.exit(f'{a.out} exists: remove it first (this tool never appends to an outbox)')

    stream = []
    for line in Path(a.raw).read_text(encoding='utf-8').splitlines():
        if line.strip():
            r = json.loads(line)
            stream.append((r['t_recv'], 'snap', r))
    stream += [(t, 'lost', e) for t, e in link_losses(a.outbox, a.run_id)]
    stream.sort(key=lambda x: x[0])

    schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
    box = Outbox(a.out, a.edge_id, jsonschema.Draft202012Validator(schema))
    d = Deriver(a.edge_id, a.run_id, 'modbus_poll', a.poll_ms)
    topic = f'wafercell/{a.edge_id}/plc/events'
    n = 0
    for t, what, x in stream:
        evs = d.source_lost(t, x) if what == 'lost' else d.update(t, x['hr'], x['co'])
        for ev in evs:
            if ev['kind'] == 'edge_start':
                ev['data']['note'] = f'replayed by tools/rederive.py from {Path(a.raw).name}'
        if evs:
            box.add(evs, topic)
            n += len(evs)
    box.close()

    db = sqlite3.connect(a.out)
    print(f'{n} events -> {a.out}')
    print(f'{"cycle":28s} {"end (UTC)":24s} {"result":7s} {"s":>7s} wafers pass rej')
    for (p,) in db.execute("SELECT payload FROM outbox WHERE kind = 'cycle_end' ORDER BY seq"):
        ev = json.loads(p)
        dd = ev['data']
        print(f'{ev["cycle_id"]:28s} {ev["ts_edge"]:24s} {dd["result"]:7s} {dd["duration_s"]!s:>7s} '
              f'{dd["wafers"]:6d} {dd["passed"]!s:>4s} {dd["rejected"]!s:>3s}')
    db.close()


if __name__ == '__main__':
    main()
