#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Rebuild the events of one or more bench runs from what the edge actually read, with the current Deriver.

    python tools/rederive.py --out runs/bench3/events.sqlite --export data/bench3 \\
        --run runs/bench3/2026-11-30/raw_changes.jsonl bench3-2026-11-30 \\
        --run runs/bench3/2026-12-01/raw_changes.jsonl bench3-2026-12-01

Inputs, both written live at the bench by edge_node.py:
  --run RAW RUN_ID  the raw log (every poll in which a register or coil changed; t_recv = the poll's
                    receive time, ns) and the run id the live edge used for it
  --outbox          the live outbox; only its source_lost events are taken from it, because a failed
                    poll leaves no line in the raw log. Their timestamps are the original ones.
Runs are replayed in the order given into ONE new outbox, so seq is unique for the edge across all of
them (the cloud's key is (edge_id, seq)). --export also writes <dir>/<day>/events.jsonl per run.

Nothing is invented: each event is derived from a snapshot that was read from the PLC, at the time
it was read. The live outbox stays untouched as the original record.

Why: the live outbox of the first bench sessions holds events from older Deriver versions
(homing-only STARTs counted as cycles, cycle ids reused after an edge restart, an inspection event
for a register restored by a PLC download). Replaying the raw log fixes the record without editing it.
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import jsonschema                                     # noqa: E402

from edge.edge_node import Outbox                     # noqa: E402
from wafercell.config import PREFIX                   # noqa: E402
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


def replay(raw, run_id, a, box, topic):
    stream = []
    for line in Path(raw).read_text(encoding='utf-8').splitlines():
        if line.strip():
            r = json.loads(line)
            stream.append((r['t_recv'], 'snap', r))
    stream += [(t, 'lost', e) for t, e in link_losses(a.outbox, run_id)]
    stream.sort(key=lambda x: x[0])
    d = Deriver(a.edge_id, run_id, 'modbus_poll', a.poll_ms)
    done = []
    for t, what, x in stream:
        evs = d.source_lost(t, x) if what == 'lost' else d.update(t, x['hr'], x['co'])
        for ev in evs:
            if ev['kind'] == 'edge_start':
                ev['data']['note'] = f'replayed by tools/rederive.py from {Path(raw).parent.name}/{Path(raw).name}'
        if evs:
            box.add(evs, topic)
            done += evs
    return done


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', nargs=2, action='append', required=True, metavar=('RAW', 'RUN_ID'))
    ap.add_argument('--edge-id', default='edge01')
    ap.add_argument('--outbox', default=str(ROOT / 'runs' / 'edge' / 'edge01' / 'outbox.sqlite'),
                    help='live outbox to take source_lost events from (read-only)')
    ap.add_argument('--out', required=True, help='new outbox file; must not exist')
    ap.add_argument('--export', help='directory: also write <dir>/<day>/events.jsonl for each run')
    ap.add_argument('--poll-ms', type=float, default=100.0)
    a = ap.parse_args()
    if Path(a.out).exists():
        sys.exit(f'{a.out} exists: remove it first (this tool never appends to an outbox)')

    schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
    box = Outbox(a.out, a.edge_id, jsonschema.Draft202012Validator(schema))
    topic = f'{PREFIX}/plc/events'                    # the edge's own topic (edge_node.py)
    for raw, run_id in a.run:
        evs = replay(raw, run_id, a, box, topic)
        msg = f'{run_id}: {len(evs)} events, seq {evs[0]["seq"]}-{evs[-1]["seq"]}' if evs else f'{run_id}: no events'
        if a.export and evs:
            out = Path(a.export) / run_id.split('-', 1)[1] / 'events.jsonl'
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(out, 'w', encoding='utf-8', newline='\n') as f:
                for ev in evs:
                    f.write(json.dumps(ev, separators=(',', ':')) + '\n')
            msg += f' -> {out}'
        print(msg)
    box.close()

    db = sqlite3.connect(a.out)
    print(f'{"cycle":28s} {"end (UTC)":24s} {"result":7s} {"s":>7s} wafers pass rej')
    for (p,) in db.execute("SELECT payload FROM outbox WHERE kind = 'cycle_end' ORDER BY seq"):
        ev = json.loads(p)
        dd = ev['data']
        print(f'{ev["cycle_id"]:28s} {ev["ts_edge"]:24s} {dd["result"]:7s} {dd["duration_s"]!s:>7s} '
              f'{dd["wafers"]:6d} {dd["passed"]!s:>4s} {dd["rejected"]!s:>3s}')
    db.close()


if __name__ == '__main__':
    main()
