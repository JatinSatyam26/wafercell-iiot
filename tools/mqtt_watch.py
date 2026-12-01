#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Subscribe to the cell's topic tree and check what arrives: one line per
message, and at the end a delivery check per edge (sequence numbers received,
duplicates, gaps).

    python tools/mqtt_watch.py --broker local --duration 60
    python tools/mqtt_watch.py --broker emqx                  # as ingest01 (subscribe-only), .env
"""
import argparse
import json
import ssl
import sys
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'edge'))

import paho.mqtt.client as mqtt  # noqa: E402
from paho.mqtt.enums import CallbackAPIVersion  # noqa: E402

from edge_node import PREFIX, load_env  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--broker', choices=['local', 'emqx'], default='local')
    ap.add_argument('--env', default=str(ROOT / '.env'))
    ap.add_argument('--ca', default=str(ROOT / 'certs' / 'emqxsl-ca.crt'))
    ap.add_argument('--topic', default=f'{PREFIX}/#')
    ap.add_argument('--duration', type=float, default=0, help='s, then print the delivery check (0 = until Ctrl+C)')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--out', help='also write every event payload to this JSONL file')
    a = ap.parse_args()

    env = load_env(a.env)
    v5 = a.broker == 'emqx'
    c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=f'watch-{uuid.uuid4().hex[:6]}',
                    protocol=mqtt.MQTTv5 if v5 else mqtt.MQTTv311, clean_session=None if v5 else True)
    if a.broker == 'emqx':
        host, port = env.get('EMQX_HOST'), int(env.get('EMQX_PORT') or 8883)
        c.username_pw_set(env.get('EMQX_INGEST_USER'), env.get('EMQX_INGEST_PASSWORD'))
        c.tls_set_context(ssl.create_default_context(cafile=a.ca))
    else:
        host, port = '127.0.0.1', 1883

    seqs = defaultdict(list)
    counts = defaultdict(int)
    lock = threading.Lock()
    out = open(a.out, 'a', encoding='utf-8') if a.out else None

    def on_connect(client, userdata, flags, rc, props=None):
        print(f'[watch] connected to {host}:{port}: {rc}; subscribing {a.topic}', flush=True)
        client.subscribe(a.topic, qos=1)

    def on_message(client, userdata, msg):
        with lock:
            counts[msg.topic] += 1
        try:
            p = json.loads(msg.payload)
        except ValueError:
            print(f'[watch] non-JSON on {msg.topic}: {msg.payload[:80]!r}', flush=True)
            return
        if msg.topic.endswith('/plc/events'):
            with lock:
                seqs[p.get('edge_id')].append(p.get('seq'))
            if out:
                out.write(json.dumps(p, separators=(',', ':')) + '\n')
            if not a.quiet:
                d = p.get('data', {})
                extra = {k: d[k] for k in ('from_step', 'to_step', 'code', 'text', 'result_name', 'duration_s')
                         if k in d}
                print(f'  {p["edge_id"]} #{p["seq"]:<6} {p["ts_edge"][11:23]} {p["kind"]:15s} step '
                      f'{p["step"]!s:>3} {p["e10"]:16s} {extra}', flush=True)
        elif not a.quiet:
            tail = msg.topic[len(PREFIX) + 1:]
            brief = {k: p.get(k) for k in ('online', 'step', 'e10', 'fault_code', 'last_seq', 'outbox', 'reason')
                     if k in p}
            print(f'  [{tail}{" retained" if msg.retain else ""}] {brief}', flush=True)

    c.on_connect, c.on_message = on_connect, on_message
    c.reconnect_delay_set(1, 2)
    c.connect(host, port, 30)
    c.loop_start()
    try:
        if a.duration:
            time.sleep(a.duration)
        else:
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    c.loop_stop()
    c.disconnect()
    if out:
        out.close()
    print('\n=== delivery check ===')
    for t, n in sorted(counts.items()):
        print(f'{n:7d}  {t}')
    for edge, s in seqs.items():
        got = [x for x in s if isinstance(x, int)]
        uniq = sorted(set(got))
        dupes = len(got) - len(uniq)
        gaps = sorted(set(range(uniq[0], uniq[-1] + 1)) - set(uniq)) if uniq else []
        in_order = all(x < y for x, y in zip(got, got[1:]))
        print(f'{edge}: {len(got)} events, seq {uniq[0] if uniq else "-"}..{uniq[-1] if uniq else "-"}, '
              f'unique {len(uniq)}, duplicates {dupes}, gaps {len(gaps)}{" " + str(gaps[:20]) if gaps else ""}, '
              f'{"in order" if in_order else "NOT in order (redelivery after a reconnect)"}')


if __name__ == '__main__':
    main()
