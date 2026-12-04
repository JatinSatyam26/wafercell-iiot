#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Turn the published event files (data/bench3/<day>/events.jsonl) back into an edge outbox, so they can be sent
through the pipeline (edge_node.py --drain-only) into your own cloud database.

    python tools/jsonl_to_outbox.py --out runs/bench3/events.sqlite data/bench3/2026-11-30/events.jsonl \
        data/bench3/2026-12-01/events.jsonl data/bench3/2026-12-03/events.jsonl

Every event keeps its published seq, so the files must be given in date order. Seq 181-191 are not used in the
published stream (see data/bench3/README.md): they stay a gap, exactly as in the cloud database.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import jsonschema                                     # noqa: E402

from edge.edge_node import Outbox                     # noqa: E402
from wafercell.config import PREFIX                   # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('files', nargs='+')
ap.add_argument('--out', required=True, help='new outbox file; must not exist')
a = ap.parse_args()
if Path(a.out).exists():
    sys.exit(f'{a.out} exists')
events = [json.loads(line) for f in a.files for line in Path(f).read_text(encoding='utf-8').splitlines() if line.strip()]
edges = {e['edge_id'] for e in events}
if len(edges) != 1:
    sys.exit(f'one edge per outbox, found {sorted(edges)}')
schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
box = Outbox(a.out, edges.pop(), jsonschema.Draft202012Validator(schema))
try:
    box.add(events, f'{PREFIX}/plc/events', keep_seq=True)
except ValueError as e:
    box.close()
    Path(a.out).unlink()
    sys.exit(f'{e}. Give the files in date order.')
box.close()
print(f'{len(events)} events -> {a.out}; seq {events[0]["seq"]}-{events[-1]["seq"]}, as published')
