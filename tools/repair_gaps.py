#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Find events the cloud database is missing and have the edge send them again.

    python tools/repair_gaps.py --db neon-ingest          # report and repair
    python tools/repair_gaps.py --db local --dry-run      # report only

The edge's outbox keeps every event it ever produced. If events were lost
between the broker and the database (for example the ingestor was down and the
broker did not keep its session), the database shows gaps in the edge's
sequence numbers (cell.ingest_status.missing_seqs). This tool lists those gaps
and marks the same rows unsent in the edge's outbox on this machine; a running
edge_node.py notices within 5 s and publishes them again. Rows already stored
are ignored by the database (ON CONFLICT DO NOTHING), so repairing twice is
harmless.
"""
import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from wafercell.config import db_url  # noqa: E402

GAPS = """
SELECT seq + 1 AS gap_from, next_seq - 1 AS gap_to
FROM (SELECT seq, lead(seq) OVER (ORDER BY seq) AS next_seq FROM cell.events WHERE edge_id = %s) s
WHERE next_seq > seq + 1
ORDER BY gap_from
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--db', default='neon-ingest', help='local | neon-ingest | neon | a postgresql:// URL')
    ap.add_argument('--edge-id', default='edge01')
    ap.add_argument('--outbox', default=None, help='default runs/edge/<edge-id>/outbox.sqlite')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    outbox = Path(a.outbox or ROOT / 'runs' / 'edge' / a.edge_id / 'outbox.sqlite')

    with psycopg.connect(db_url(a.db), connect_timeout=15) as conn:
        gaps = conn.execute(GAPS, (a.edge_id,)).fetchall()
        top = conn.execute('SELECT max(seq) FROM cell.events WHERE edge_id = %s', (a.edge_id,)).fetchone()[0] or 0
    ob = sqlite3.connect(str(outbox))
    settled = time.time_ns() - 30_000_000_000             # ignore rows younger than 30 s: still in transit
    ob_last = ob.execute('SELECT COALESCE(MAX(seq), 0) FROM outbox WHERE created_ns < ?', (settled,)).fetchone()[0]
    if ob_last > top:                                      # sent by the edge but newer than anything stored
        gaps.append((top + 1, ob_last))
    missing = sum(t - f + 1 for f, t in gaps)
    print(f'{a.edge_id}: database has up to seq {top}, outbox up to {ob_last}; '
          f'{len(gaps)} gap(s), {missing} event(s) missing: {gaps[:10]}{" ..." if len(gaps) > 10 else ""}')
    if not gaps or a.dry_run:
        return
    n = 0
    for f, t in gaps:
        n += ob.execute('UPDATE outbox SET acked_ns = NULL WHERE seq BETWEEN ? AND ?', (f, t)).rowcount
    ob.commit()
    ob.close()
    print(f'marked {n} outbox row(s) unsent; a running edge_node.py resends them within about 5 s')


if __name__ == '__main__':
    main()
