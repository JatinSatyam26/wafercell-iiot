#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Cloud ingestor: MQTT (the broker) -> PostgreSQL (the single source of truth).

    python cloud/cloud_ingest.py                          # Azure IoT Hub -> Neon (login ingest_rw)
    python cloud/cloud_ingest.py --broker local --db local   # offline test: local broker -> laptop PostgreSQL
    python cloud/cloud_ingest.py --broker emqx            # EMQX Cloud (MQTT 5/TLS) -> Neon

Azure IoT Hub: the edge publishes to the hub over MQTT/TLS with its own device key; this ingestor reads
the hub's built-in Event Hub-compatible endpoint (AMQP over TLS) with a receive-only policy (ingest-read)
and its own consumer group. It starts at the oldest message the hub still holds (1 day on the F1 tier);
anything already stored is a duplicate and is dropped by the key below, so a restart loses nothing. Each
message carries the device id the hub authenticated, and an event whose edge_id is not that device is
rejected: a device can only report as itself.

Delivery guarantees, end to end:
  * A persistent MQTT session (fixed client id, clean start off, 7-day session expiry on MQTT 5), so the broker
    queues events while the ingestor is down and hands them over when it returns.
  * Manual acknowledgement: a message's PUBACK is sent only AFTER its row is committed to the database. If the
    ingestor or the database fails in between, the broker delivers the message again.
  * INSERT ... ON CONFLICT (edge_id, seq) DO NOTHING: a message delivered twice is stored once.
  * Messages that are not valid JSON or fail the event schema go to cell.ingest_rejects, never silently away.
The database connection is closed after --idle-close s without traffic, so Neon can scale to zero.
"""
import argparse
import json
import queue
from collections import namedtuple
import ssl
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402
import paho.mqtt.client as mqtt  # noqa: E402
import psycopg  # noqa: E402
from paho.mqtt.enums import CallbackAPIVersion  # noqa: E402
from paho.mqtt.packettypes import PacketTypes  # noqa: E402
from paho.mqtt.properties import Properties  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from wafercell.config import PREFIX, db_url, load_env  # noqa: E402

TOPIC_EVENTS = f'{PREFIX}/plc/events'
TOPIC_STATUS = f'{PREFIX}/+/status'
INSERT_EVENT = """
INSERT INTO cell.events (edge_id, seq, run_id, kind, ts_edge, ts_source, cycle_id, disk, step, step_name, e10,
                         data, regs, coils, poll_ms)
VALUES (%(edge_id)s, %(seq)s, %(run_id)s, %(kind)s, %(ts_edge)s, %(ts_source)s, %(cycle_id)s, %(disk)s, %(step)s,
        %(step_name)s, %(e10)s, %(data)s, %(regs)s, %(coils)s, %(poll_ms)s)
ON CONFLICT (edge_id, seq) DO NOTHING
"""
UPSERT_STATUS = """
INSERT INTO cell.edge_status (edge_id, online, ts_edge, payload, ts_received)
VALUES (%s, %s, %s, %s, clock_timestamp())
ON CONFLICT (edge_id) DO UPDATE SET online = EXCLUDED.online, ts_edge = EXCLUDED.ts_edge,
                                    payload = EXCLUDED.payload, ts_received = EXCLUDED.ts_received
"""
INSERT_REJECT = 'INSERT INTO cell.ingest_rejects (topic, reason, payload) VALUES (%s, %s, %s)'


Msg = namedtuple('Msg', 'topic payload device', defaults=(None,))


def parse_ts(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')) if s else None


class Ingestor:
    def __init__(self, a):
        self.a = a
        schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
        self.validator = jsonschema.Draft202012Validator(schema)
        self.q = queue.Queue()
        self.conn = None
        self.last_db = 0.0
        self.stop = threading.Event()
        self.stats = {'received': 0, 'inserted': 0, 'duplicates': 0, 'status': 0, 'rejected': 0, 'db_errors': 0,
                      'acked': 0}
        self.last_latency = None
        v5 = a.mqtt_version == '5'
        self.v5 = v5
        if a.broker == 'azure':                         # Event Hub consumer instead of MQTT (run_azure)
            return
        self.c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=a.client_id,
                             protocol=mqtt.MQTTv5 if v5 else mqtt.MQTTv311,
                             clean_session=None if v5 else False, manual_ack=True)
        if a.username:
            self.c.username_pw_set(a.username, a.password)
        if a.tls:
            ctx = ssl.create_default_context(cafile=a.ca)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self.c.tls_set_context(ctx)
        self.c.reconnect_delay_set(1, 30)
        self.c.on_connect = self.on_connect
        self.c.on_disconnect = self.on_disconnect
        self.c.on_message = self.on_message

    # ---- MQTT
    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            print(f'[mqtt] connect refused: {reason_code}', flush=True)
            return
        present = getattr(flags, 'session_present', None)
        print(f'[mqtt] connected to {self.a.broker_host}:{self.a.broker_port} as {self.a.client_id} '
              f'({"MQTT 5" if self.v5 else "MQTT 3.1.1"}, {"TLS" if self.a.tls else "no TLS"}, '
              f'session present: {present})', flush=True)
        client.subscribe([(TOPIC_EVENTS, 1), (TOPIC_STATUS, 1)])

    def on_message(self, client, userdata, msg):
        self.stats['received'] += 1
        self.q.put(msg)

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        print(f'[mqtt] disconnected ({reason_code}); the broker keeps the session', flush=True)

    # ---- database
    def db(self):
        if self.conn is None or self.conn.closed:
            self.conn = psycopg.connect(self.a.db_url, connect_timeout=15, autocommit=False)
        self.last_db = time.monotonic()
        return self.conn

    def close_db(self):
        if self.conn is not None and not self.conn.closed:
            self.conn.close()
        self.conn = None

    def write_batch(self, msgs):
        """Validate and write one batch in one transaction. Returns True when committed."""
        rows, statuses, rejects = [], [], []
        for m in msgs:
            try:
                p = json.loads(m.payload)
            except ValueError as e:
                rejects.append((m.topic, f'bad JSON: {e}', m.payload[:4000].decode('utf-8', 'replace')))
                continue
            device = getattr(m, 'device', None)        # set by Azure IoT Hub; a plain MQTT message has none
            if device and isinstance(p, dict) and p.get('edge_id') != device:
                rejects.append((m.topic, f'edge_id {p.get("edge_id")!r} sent by device {device!r}',
                                m.payload[:4000].decode('utf-8', 'replace')))
                continue
            if m.topic == TOPIC_EVENTS:
                errs = sorted(self.validator.iter_errors(p), key=lambda e: e.path)
                if errs:
                    rejects.append((m.topic, f'schema: {errs[0].message[:300]}',
                                    m.payload[:4000].decode('utf-8', 'replace')))
                    continue
                rows.append({**p, 'ts_edge': parse_ts(p['ts_edge']), 'data': Jsonb(p['data']),
                             'regs': Jsonb(p['regs']), 'coils': Jsonb(p['coils'])})
            elif m.topic.endswith('/status'):
                edge = m.topic.split('/')[-2]
                statuses.append((edge, bool(p.get('online')), parse_ts(p.get('ts')), Jsonb(p)))
        conn = self.db()
        with conn.cursor() as cur:
            inserted = 0
            for r in rows:                              # rowcount per row tells new rows from duplicates
                cur.execute(INSERT_EVENT, r)
                inserted += cur.rowcount
            for s in statuses:
                cur.execute(UPSERT_STATUS, s)
            for rj in rejects:
                cur.execute(INSERT_REJECT, rj)
        conn.commit()
        self.stats['inserted'] += inserted
        self.stats['duplicates'] += len(rows) - inserted
        self.stats['status'] += len(statuses)
        self.stats['rejected'] += len(rejects)
        if rows:
            self.last_latency = (datetime.now(rows[-1]['ts_edge'].tzinfo) - rows[-1]['ts_edge']).total_seconds()
        for rj in rejects:
            print(f'[ingest] REJECTED on {rj[0]}: {rj[1]}', flush=True)
        return True

    def run(self):
        a = self.a
        props = None
        if self.v5:
            props = Properties(PacketTypes.CONNECT)
            props.SessionExpiryInterval = 7 * 24 * 3600
        self.c.connect_async(a.broker_host, a.broker_port, keepalive=30,
                             clean_start=False if self.v5 else mqtt.MQTT_CLEAN_START_FIRST_ONLY, properties=props)
        self.c.loop_start()
        next_report = time.monotonic() + 10
        pending = []
        while not self.stop.is_set():
            deadline = time.monotonic() + a.flush_ms / 1000.0
            while len(pending) < a.batch and time.monotonic() < deadline:
                try:
                    pending.append(self.q.get(timeout=max(0.0, deadline - time.monotonic())))
                except queue.Empty:
                    break
            if pending:
                try:
                    self.write_batch(pending)
                except psycopg.Error as e:
                    self.stats['db_errors'] += 1
                    print(f'[ingest] database error, batch of {len(pending)} kept and retried '
                          f'(not acknowledged): {str(e).strip()[:200]}', flush=True)
                    self.close_db()
                    self.stop.wait(min(30, 2 ** min(self.stats['db_errors'], 5)))
                    continue
                for m in pending:                       # PUBACK only now that the rows are committed
                    self.c.ack(m.mid, m.qos)
                    self.stats['acked'] += 1
                pending = []
            elif self.conn is not None and time.monotonic() - self.last_db > a.idle_close:
                self.close_db()                         # let Neon scale to zero
            if time.monotonic() >= next_report:
                next_report = time.monotonic() + 10
                s = self.stats
                lat = f', last edge->db {self.last_latency:.2f} s' if self.last_latency is not None else ''
                print(f'[ingest] received {s["received"]}, inserted {s["inserted"]}, duplicates {s["duplicates"]}, '
                      f'status {s["status"]}, rejected {s["rejected"]}, db errors {s["db_errors"]}{lat}', flush=True)

    def report(self):
        s = self.stats
        lat = f', last edge->db {self.last_latency:.2f} s' if self.last_latency is not None else ''
        print(f'[ingest] received {s["received"]}, inserted {s["inserted"]}, duplicates {s["duplicates"]}, '
              f'status {s["status"]}, rejected {s["rejected"]}, db errors {s["db_errors"]}{lat}', flush=True)

    def run_azure(self):
        from azure.eventhub import EventHubConsumerClient
        a = self.a
        client = EventHubConsumerClient.from_connection_string(a.eh_conn, consumer_group=a.consumer_group)
        self.eh = client
        next_report = [time.monotonic() + 10]

        def on_batch(ctx, events):
            msgs = []
            for ev in events:
                props = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
                         for k, v in (ev.properties or {}).items()}
                sysp = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
                        for k, v in (ev.system_properties or {}).items()}
                msgs.append(Msg(props.get('uns', ''), ev.body_as_str(encoding='utf-8').encode('utf-8'),
                                sysp.get('iothub-connection-device-id')))
            self.stats['received'] += len(msgs)
            while msgs and not self.stop.is_set():
                try:
                    self.write_batch(msgs)
                    break
                except psycopg.Error as e:              # keep the batch and retry: the hub still holds it
                    self.stats['db_errors'] += 1
                    print(f'[ingest] database error, retrying the batch: {str(e).strip()[:200]}', flush=True)
                    self.close_db()
                    self.stop.wait(min(30, 2 ** min(self.stats['db_errors'], 5)))
            if self.conn is not None and time.monotonic() - self.last_db > a.idle_close:
                self.close_db()
            if time.monotonic() >= next_report[0]:
                next_report[0] = time.monotonic() + 10
                self.report()

        def on_error(ctx, err):
            print(f'[azure] {type(err).__name__}: {str(err)[:200]} (the client reconnects)', flush=True)

        print(f'[azure] reading {a.eh_name} (consumer group {a.consumer_group}) from the oldest retained message',
              flush=True)
        with client:
            client.receive_batch(on_event_batch=on_batch, on_error=on_error, starting_position='-1',
                                 max_batch_size=a.batch, max_wait_time=1)

    def shutdown(self):
        self.stop.set()
        if self.a.broker == 'azure':
            if getattr(self, 'eh', None):
                self.eh.close()
            self.close_db()
            return
        self.c.disconnect()
        self.c.loop_stop()
        self.close_db()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--broker', choices=['azure', 'emqx', 'local'], default='azure')
    ap.add_argument('--db', default='neon-ingest', help='neon-ingest (default) | local | a postgresql:// URL')
    ap.add_argument('--client-id', default='ingest01-svc', help='fixed: the broker keeps this session')
    ap.add_argument('--ca', default=str(ROOT / 'certs' / 'emqxsl-ca.crt'))
    ap.add_argument('--batch', type=int, default=100)
    ap.add_argument('--flush-ms', type=int, default=500)
    ap.add_argument('--idle-close', type=float, default=60.0, help='s without traffic before closing the DB link')
    ap.add_argument('--duration', type=float, default=0, help='s to run (0 = until Ctrl+C)')
    a = ap.parse_args()
    env = load_env()
    a.db_url = db_url(a.db, env)
    a.username = a.password = None
    if a.broker == 'azure':
        a.eh_conn, a.consumer_group = env.get('AZURE_EH_CONN'), env.get('AZURE_EH_CONSUMER_GROUP') or '$Default'
        if not a.eh_conn:
            sys.exit('AZURE_EH_CONN missing in .env (Event Hub-compatible endpoint of the hub, policy ingest-read)')
        a.eh_name = dict(kv.split('=', 1) for kv in a.eh_conn.split(';') if '=' in kv).get('EntityPath', '?')
        a.broker_host, a.broker_port, a.mqtt_version, a.tls = env.get('AZURE_IOTHUB_HOST'), 5671, None, True
    elif a.broker == 'emqx':
        a.broker_host, a.broker_port = env.get('EMQX_HOST'), int(env.get('EMQX_PORT') or 8883)
        a.mqtt_version, a.tls = '5', True
        a.username, a.password = env.get('EMQX_INGEST_USER'), env.get('EMQX_INGEST_PASSWORD')
        if not a.broker_host or 'xxxx' in a.broker_host or not a.password:
            sys.exit('EMQX_HOST / EMQX_INGEST_PASSWORD not set in .env (or use --broker local)')
    else:
        a.broker_host, a.broker_port, a.mqtt_version, a.tls = '127.0.0.1', 1883, '3.1.1', False

    ing = Ingestor(a)
    db_name = a.db if '://' not in a.db else 'given URL'
    print(f'cloud_ingest: {a.broker_host}:{a.broker_port} -> database {db_name}; topics {TOPIC_EVENTS}, '
          f'{TOPIC_STATUS}', flush=True)
    t = threading.Thread(target=ing.run_azure if a.broker == 'azure' else ing.run, daemon=True)
    t.start()
    t_end = time.monotonic() + a.duration if a.duration else None
    try:
        while t.is_alive() and (t_end is None or time.monotonic() < t_end):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    died = not t.is_alive()                         # the ingest thread ended on its own: an error, see above
    ing.shutdown()
    t.join(timeout=5)
    print(f'cloud_ingest stopped: {ing.stats}', flush=True)
    if died:
        sys.exit('cloud_ingest: the ingest thread stopped on an error (above). Nothing it had not committed was '
                 'acknowledged, so the broker (or IoT Hub) still holds it: fix the cause and start the ingestor again.')


if __name__ == '__main__':
    main()
