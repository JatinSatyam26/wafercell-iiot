#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Edge node: the cell's PLC (read-only Modbus TCP) -> events -> local outbox ->
MQTT over TLS to the cloud broker.

    # stand-in PLC + local test broker (MQTT 3.1.1, no TLS): fully offline
    python edge/edge_node.py --broker local
    # stand-in PLC + EMQX Cloud (MQTT 5 over TLS, edge01's credentials from .env)
    python edge/edge_node.py --broker emqx
    # the real cell, bench 3, read-only
    python edge/edge_node.py --plc-host 192.168.10.10 --plc-port 502 --broker emqx

What it does, in the order data flows:
  1. POLL      one FC03 read (holding 0-52) and one FC01 read (coils 0-16) every
               --poll-ms. Only read function codes exist in this program
               (wafercell/modbus_ro.py has no write method).
  2. DERIVE    wafercell/derive.py turns snapshots into events: step changes,
               cycle start/end, each wafer, the camera's verdict, faults and
               their clearing, PLC lost/restored. Each event is checked against
               schemas/wafercell.event.v1.json before it is stored.
  3. OUTBOX    every event gets the next sequence number and is written to a
               local SQLite outbox BEFORE any network send. Nothing is lost if
               the network, the broker or this program goes down; the backlog
               drains when the link returns. The outbox is permanent: (edge_id,
               seq) never repeats, which is what makes cloud storage
               idempotent.
  4. PUBLISH   events in sequence order, QoS 1, to asu/poly/rsil/wafercell/plc/events;
               a row is marked sent only when the broker's PUBACK arrives. Also
               a retained state snapshot (.../plc/state) and a retained edge
               status with Last Will (.../<edge_id>/status). At most --max-rate
               messages a second (EMQX Serverless allows 10 per client) and a
               hard --max-per-hour kill switch so a bug cannot burn the free
               quota; the outbox keeps everything while throttled.

The edge opens no inbound port and never writes to the PLC.
"""
import argparse
import base64
import hashlib
import hmac
import json
import logging
import signal
import sqlite3
import ssl
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402
import paho.mqtt.client as mqtt  # noqa: E402
from paho.mqtt.enums import CallbackAPIVersion  # noqa: E402
from paho.mqtt.properties import Properties  # noqa: E402
from paho.mqtt.packettypes import PacketTypes  # noqa: E402

from wafercell.derive import Deriver, e10_state, utc_iso_ms  # noqa: E402
from wafercell.cellmap import FAULT_TEXT, STEP_NAMES  # noqa: E402
from wafercell.modbus_ro import READ_ERRORS, ReadOnlyModbus  # noqa: E402

VERSION = 'edge_node 1.0'
PREFIX = 'asu/poly/rsil/wafercell'                    # ISA-95: enterprise/site/area/work centre
AZURE_API = '2021-04-12'


def azure_sas(host, device_id, key_b64, ttl_s):
    """Azure IoT Hub device SAS token: HMAC-SHA256 of '<resource>\\n<expiry>' with the device's own key."""
    sr = quote(f'{host}/devices/{device_id}', safe='')
    se = int(time.time()) + int(ttl_s)
    sig = base64.b64encode(hmac.new(base64.b64decode(key_b64), f'{sr}\n{se}'.encode(), hashlib.sha256).digest())
    return f'SharedAccessSignature sr={sr}&sig={quote(sig, safe="")}&se={se}'


def load_env(path):
    """KEY=VALUE lines; an inline ' #' comment is dropped (a '#' inside a password is kept)."""
    env = {}
    if Path(path).exists():
        for line in Path(path).read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            v = v.split(' #', 1)[0].strip().strip('"').strip("'")
            env[k.strip()] = v
    return env


def now_iso():
    return utc_iso_ms(time.time_ns())


# ======================================================================= outbox
class Outbox:
    """SQLite store-and-forward queue. Written before every send; a row is acked only on PUBACK."""

    def __init__(self, path, edge_id, validator):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.edge_id = edge_id
        self.validator = validator
        with self.lock:
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY, edge_id TEXT NOT NULL, '
                            'kind TEXT, topic TEXT NOT NULL, payload TEXT NOT NULL, created_ns INTEGER NOT NULL, '
                            'acked_ns INTEGER)')
            self.db.execute('CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(seq) WHERE acked_ns IS NULL')
            other = self.db.execute('SELECT DISTINCT edge_id FROM outbox WHERE edge_id != ?', (edge_id,)).fetchall()
        if other:
            sys.exit(f'outbox {path} belongs to edge {other[0][0]}, not {edge_id}: use another --outbox')

    def add(self, events, topic, keep_seq=False):
        """Assign seq, validate, insert atomically. Returns the stored events.
        keep_seq=True (re-sending published files only): each event keeps its own seq, which must be higher than
        every seq already in the outbox; gaps in the published numbering stay gaps."""
        t = time.time_ns()
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                seq = (self.db.execute('SELECT COALESCE(MAX(seq), 0) FROM outbox').fetchone()[0])
                for ev in events:
                    if keep_seq:
                        if not isinstance(ev.get('seq'), int) or ev['seq'] <= seq:
                            raise ValueError(f"seq {ev.get('seq')} is not above {seq}: events must be in seq order")
                        seq = ev['seq']
                    else:
                        seq += 1
                    ev['seq'] = seq
                    self.validator.validate(ev)
                    self.db.execute('INSERT INTO outbox (seq, edge_id, kind, topic, payload, created_ns) '
                                    'VALUES (?, ?, ?, ?, ?, ?)',
                                    (seq, self.edge_id, ev['kind'], topic,
                                     json.dumps(ev, separators=(',', ':')), t))
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise
        return events

    def pending(self, after_seq, limit):
        with self.lock:
            return self.db.execute('SELECT seq, topic, payload FROM outbox WHERE acked_ns IS NULL AND seq > ? '
                                   'ORDER BY seq LIMIT ?', (after_seq, limit)).fetchall()

    def first_pending(self):
        with self.lock:
            r = self.db.execute('SELECT MIN(seq) FROM outbox WHERE acked_ns IS NULL').fetchone()[0]
        return r

    def ack(self, seq):
        with self.lock:
            self.db.execute('UPDATE outbox SET acked_ns = ? WHERE seq = ? AND acked_ns IS NULL',
                            (time.time_ns(), seq))

    def requeue(self, seq_from, seq_to):
        with self.lock:
            n = self.db.execute('UPDATE outbox SET acked_ns = NULL WHERE seq BETWEEN ? AND ?',
                                (seq_from, seq_to)).rowcount
        return n

    def max_cycle_no(self, run_id):
        """Highest cycle number this run already used, so a restarted edge never reuses a cycle_id."""
        with self.lock:
            r = self.db.execute("SELECT MAX(CAST(json_extract(payload, '$.data.cycle_no') AS INTEGER)) FROM outbox "
                                "WHERE kind = 'cycle_start' AND json_extract(payload, '$.run_id') = ?",
                                (run_id,)).fetchone()[0]
        return r or 0

    def stats(self):
        with self.lock:
            pending, last, = self.db.execute('SELECT COUNT(*) FILTER (WHERE acked_ns IS NULL), MAX(seq) '
                                             'FROM outbox').fetchone()
            acked = self.db.execute('SELECT MAX(seq) FROM outbox WHERE acked_ns IS NOT NULL').fetchone()[0]
        return {'pending': pending or 0, 'last_seq': last or 0, 'last_acked': acked or 0}

    def close(self):
        with self.lock:
            self.db.close()


# ===================================================================== publisher
class Publisher:
    """Drains the outbox in sequence order over MQTT, QoS 1, ack on PUBACK; also the retained
    state snapshot and the edge status (birth, heartbeat, Last Will). All sends go through one
    thread and one rate limit."""

    WINDOW = 20                                          # QoS 1 messages in flight at once

    def __init__(self, a, outbox, status_fn):
        self.a, self.outbox, self.status_fn = a, outbox, status_fn
        self.topic_status = f'{PREFIX}/{a.edge_id}/status'
        self.topic_state = f'{PREFIX}/plc/state'
        self.connected = False
        self.killed = False
        self.lock = threading.Lock()
        self.mid2seq = {}
        self.early = {}                                  # mid -> refused?, for PUBACKs that beat _send
        self.sent_upto = 0
        self.sent_times = deque()
        self.next_ok = 0.0
        self.state_latest = None
        self.state_dirty = False
        self.next_status = 0.0
        self.counts = {'published': 0, 'acked': 0, 'connects': 0, 'disconnects': 0}
        self.stop = threading.Event()
        v5 = a.mqtt_version == '5'
        self.v5 = v5
        self.azure = a.broker == 'azure'
        self.c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=a.client_id,
                             protocol=mqtt.MQTTv5 if v5 else mqtt.MQTTv311,
                             clean_session=None if v5 else True)
        if a.username:
            self.c.username_pw_set(a.username, a.password)
        if a.tls:
            ctx = ssl.create_default_context(cafile=a.ca) if a.ca else ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2   # hostname check stays on
            self.c.tls_set_context(ctx)
        self.c.max_inflight_messages_set(self.WINDOW)
        self.c.reconnect_delay_set(1, 30)
        self.c.will_set(self.wire(self.topic_status), json.dumps({'edge_id': a.edge_id, 'online': False, 'reason': 'last will',
                                                       'ts': None}), qos=1, retain=not self.azure)
        self.c.on_connect = self.on_connect
        self.c.on_disconnect = self.on_disconnect
        self.c.on_publish = self.on_publish

    # ---- paho callbacks (network thread)
    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            print(f'[mqtt] connect refused: {reason_code}', flush=True)
            return
        with self.lock:
            self.connected = True
            self.counts['connects'] += 1
            self.mid2seq.clear()
            self.early.clear()
            first = self.outbox.first_pending()
            self.sent_upto = (first - 1) if first else self.outbox.stats()['last_seq']
        self.next_status = 0.0                           # birth message now
        self.state_dirty = self.state_latest is not None
        print(f'[mqtt] connected to {self.a.broker_host}:{self.a.broker_port} '
              f'({"MQTT 5" if self.v5 else "MQTT 3.1.1"}, {"TLS" if self.a.tls else "no TLS"}); '
              f'resending from seq {self.sent_upto + 1}', flush=True)

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        with self.lock:
            was, self.connected = self.connected, False
            self.mid2seq.clear()
            if was:
                self.counts['disconnects'] += 1
        if was:
            print(f'[mqtt] disconnected ({reason_code}); events keep going to the outbox', flush=True)

    def on_publish(self, client, userdata, mid, reason_code=None, properties=None):
        refused = reason_code is not None and getattr(reason_code, 'is_failure', False)
        with self.lock:
            seq = self.mid2seq.pop(mid, None)
            if seq is None:                              # PUBACK before _send recorded the mid
                if len(self.early) > 1000:
                    self.early.clear()
                self.early[mid] = refused
                return
        self._acked(seq, refused, reason_code)

    def _acked(self, seq, refused, reason_code=None):
        if refused:
            print(f'[mqtt] broker refused seq {seq}: {reason_code} (kept in the outbox)', flush=True)
            return
        self.outbox.ack(seq)
        self.counts['acked'] += 1

    # ---- sending (publisher thread)
    def wire(self, topic):
        """The MQTT topic actually published. Azure IoT Hub accepts device telemetry on one topic only,
        devices/<id>/messages/events/, so the ISA-95 topic travels as the message property 'uns'."""
        if not self.azure:
            return topic
        return f'devices/{self.a.edge_id}/messages/events/' + urlencode(
            {'$.ct': 'application/json', '$.ce': 'utf-8', 'uns': topic})

    def _props(self, content_type='application/json'):
        if not self.v5:
            return None
        p = Properties(PacketTypes.PUBLISH)
        p.ContentType = content_type
        p.UserProperty = [('schema', 'wafercell.event.v1'), ('edge', self.a.edge_id)]
        return p

    def _rate_ok(self):
        now = time.monotonic()
        while self.sent_times and now - self.sent_times[0] > 3600:
            self.sent_times.popleft()
        if len(self.sent_times) >= self.a.max_per_hour:
            if not self.killed:
                self.killed = True
                print(f'[mqtt] KILL SWITCH: {self.a.max_per_hour} messages in the last hour; publishing stops, '
                      f'the outbox keeps every event', flush=True)
            return False
        if now < self.next_ok:
            time.sleep(self.next_ok - now)
        self.next_ok = max(time.monotonic(), self.next_ok) + 1.0 / self.a.max_rate
        return True

    def _send(self, topic, payload, retain=False, seq=None):
        if not self._rate_ok() or not self.connected:
            return False
        # no lock held here: paho may run on_publish on its network thread while holding its own lock
        info = self.c.publish(self.wire(topic), payload, qos=1, retain=retain and not self.azure,
                              properties=self._props())
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            return False
        with self.lock:
            early = self.early.pop(info.mid, None)
            if seq is not None and early is None:
                self.mid2seq[info.mid] = seq
        if seq is not None and early is not None:
            self._acked(seq, early)
        self.sent_times.append(time.monotonic())
        self.counts['published'] += 1
        return True

    def set_state(self, state):
        self.state_latest = state
        self.state_dirty = True

    def run(self):
        self.c.connect_async(self.a.broker_host, self.a.broker_port, keepalive=30,
                             clean_start=True if self.v5 else mqtt.MQTT_CLEAN_START_FIRST_ONLY)
        self.c.loop_start()
        next_rescan, stuck = 0.0, None
        while not self.stop.is_set():
            if not self.connected or self.killed:
                time.sleep(0.2)
                continue
            if time.monotonic() >= next_rescan:              # rows marked unsent again (tools/repair_gaps.py)
                next_rescan = time.monotonic() + 5
                first = self.outbox.first_pending()
                with self.lock:                          # act only if the same row was unsent 5 s ago too
                    if first and first == stuck and first <= self.sent_upto and not self.mid2seq:
                        print(f'[mqtt] outbox has unsent rows from seq {first}: resending', flush=True)
                        self.sent_upto = first - 1
                stuck = first
            if time.monotonic() >= self.next_status:
                self.next_status = time.monotonic() + self.a.heartbeat
                self._send(self.topic_status, json.dumps(self.status_fn(online=True)), retain=True)
            if self.state_dirty and self.state_latest is not None:
                self.state_dirty = False
                self._send(self.topic_state, json.dumps(self.state_latest), retain=True)
            with self.lock:
                room = self.WINDOW - len(self.mid2seq)
                after = self.sent_upto
            rows = self.outbox.pending(after, room) if room > 0 else []
            for seq, topic, payload in rows:
                if not self._send(topic, payload, seq=seq):
                    break
                with self.lock:
                    self.sent_upto = seq
            if not rows:
                time.sleep(0.05)

    def shutdown(self, drain_s=3.0):
        t_end = time.monotonic() + drain_s                 # give the backlog a moment to go out
        while self.connected and not self.killed and self.outbox.stats()['pending'] and time.monotonic() < t_end:
            time.sleep(0.1)
        self.stop.set()
        if self.connected:                               # graceful: say so, rather than leave it to the Will
            info = self.c.publish(self.wire(self.topic_status), json.dumps(self.status_fn(online=False, reason='shutdown')),
                                  qos=1, retain=True)
            try:
                info.wait_for_publish(3)
            except (RuntimeError, ValueError):
                pass
        self.c.disconnect()
        self.c.loop_stop()


# ========================================================================== main
def parse():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--edge-id', default='edge01')
    ap.add_argument('--run-id', default=None, help='default: UTC start time')
    ap.add_argument('--env', default=str(ROOT / '.env'), help='credentials file (never committed)')
    ap.add_argument('--plc-host', default='127.0.0.1', help='127.0.0.1 = stand-in PLC; 192.168.10.10 = bench 3')
    ap.add_argument('--plc-port', type=int, default=5020, help='5020 = stand-in PLC; 502 = the real PLC')
    ap.add_argument('--poll-ms', type=float, default=100.0)
    ap.add_argument('--outbox', default=None, help='default runs/edge/<edge-id>/outbox.sqlite (keep it: seq never repeats)')
    ap.add_argument('--broker', choices=['azure', 'emqx', 'local', 'none'], default='azure',
                    help='azure = Azure IoT Hub over TLS (MQTT 3.1.1, device SAS key); emqx = EMQX Cloud over TLS '
                         '(MQTT 5); local = tools/local_broker.py (MQTT 3.1.1, no TLS); none = outbox only')
    ap.add_argument('--broker-host')
    ap.add_argument('--broker-port', type=int)
    ap.add_argument('--mqtt-version', choices=['5', '3.1.1'])
    ap.add_argument('--ca', default=str(ROOT / 'certs' / 'emqxsl-ca.crt'), help='broker CA certificate (TLS)')
    ap.add_argument('--no-tls', action='store_true')
    ap.add_argument('--max-rate', type=float, default=8.0, help='messages per second (EMQX Serverless: 10/client)')
    ap.add_argument('--max-per-hour', type=int, default=20000, help='kill switch: stop publishing above this')
    ap.add_argument('--heartbeat', type=float, default=10.0, help='s between retained status messages')
    ap.add_argument('--requeue', nargs=2, type=int, metavar=('FROM', 'TO'),
                    help='mark outbox rows FROM..TO unsent again (resend them), then run')
    ap.add_argument('--raw-log', help='also append every poll in which a value changed to this JSONL file')
    ap.add_argument('--duration', type=float, default=0, help='s to run, then stop cleanly (0 = until Ctrl+C)')
    ap.add_argument('--quiet', action='store_true', help='no per-event console lines')
    ap.add_argument('--drain-only', action='store_true',
                    help='no PLC polling: publish what the outbox holds (e.g. a rebuilt outbox), stop when all is acked')
    ap.add_argument('--camera-url', help='wafer images: the snapshot URL of the inspection camera, e.g. '
                                         'http://127.0.0.1:8080/snapshot.jpg (see edge/image_capture.py)')
    ap.add_argument('--image-model', help='ONNX tape classifier run on each wafer image at the edge')
    ap.add_argument('--image-dir', default=None, help='default runs/images/<edge-id>')
    ap.add_argument('--no-upload', action='store_true', help='keep images local (no Azure Blob upload)')
    a = ap.parse_args()

    env = load_env(a.env)
    a.run_id = a.run_id or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H%M%SZ')
    a.outbox = a.outbox or str(ROOT / 'runs' / 'edge' / a.edge_id / 'outbox.sqlite')
    a.client_id = f'{a.edge_id}-{uuid.uuid4().hex[:6]}'
    a.username = a.password = None
    if a.broker == 'emqx':
        a.broker_host = a.broker_host or env.get('EMQX_HOST')
        a.broker_port = a.broker_port or int(env.get('EMQX_PORT') or 8883)
        a.mqtt_version = a.mqtt_version or '5'
        a.tls = not a.no_tls
        a.username, a.password = env.get('EMQX_EDGE_USER'), env.get('EMQX_EDGE_PASSWORD')
        if not a.broker_host or 'xxxx' in a.broker_host:
            sys.exit('EMQX_HOST is not set in .env (create the EMQX deployment first), or use --broker local')
        if not a.password:
            sys.exit('EMQX_EDGE_PASSWORD is empty in .env')
        if a.tls and not Path(a.ca).exists():
            sys.exit(f'CA certificate missing: {a.ca} (EMQX Overview page -> download the CA certificate)')
    elif a.broker == 'azure':
        a.broker_host = a.broker_host or env.get('AZURE_IOTHUB_HOST')
        a.broker_port = a.broker_port or 8883
        a.mqtt_version, a.tls, a.ca = '3.1.1', True, None      # TLS 1.2+, the system's trusted roots
        key = env.get(f'AZURE_DEVICE_KEY_{a.edge_id.upper()}')        # each edge has its own device identity
        if not a.broker_host or not key:
            sys.exit(f'AZURE_IOTHUB_HOST / AZURE_DEVICE_KEY_{a.edge_id.upper()} missing in .env '
                     f'(register device {a.edge_id} in the hub; see the README)')
        a.client_id = a.edge_id                                 # IoT Hub: the MQTT client id IS the device id
        a.username = f'{a.broker_host}/{a.edge_id}/?api-version={AZURE_API}'
        a.password = azure_sas(a.broker_host, a.edge_id, key, ttl_s=7 * 24 * 3600)
        if a.heartbeat < 60:
            a.heartbeat = 60.0                                  # F1 hub: 8,000 messages a day
    elif a.broker == 'local':
        a.broker_host = a.broker_host or '127.0.0.1'
        a.broker_port = a.broker_port or 1883
        a.mqtt_version = a.mqtt_version or '3.1.1'
        a.tls = False
    else:
        a.broker_host, a.broker_port, a.tls = None, None, False
    return a


def setup_images(a, deriver, outbox, topic, stats):
    """Wafer images (edge/image_capture.py): capture, edge AI, outbox event, Azure Blob upload via IoT Hub."""
    from edge.image_capture import ImageCapture, IoTHubFileUpload, UploadQueue
    out = Path(a.image_dir or ROOT / 'runs' / 'images' / a.edge_id)
    model = None
    if a.image_model:
        from wafercell.tape_model import TapeModel
        model = TapeModel(a.image_model)
        print(f'[image] edge AI: {model.path.name} (sha256 {model.sha256[:12]})', flush=True)
    uploads, prefix = None, None
    if a.broker == 'azure' and not a.no_upload:
        key = load_env(a.env).get(f'AZURE_DEVICE_KEY_{a.edge_id.upper()}')
        up = IoTHubFileUpload(a.broker_host, a.edge_id,
                              lambda: azure_sas(a.broker_host, a.edge_id, key, ttl_s=3600))
        uploads, prefix = UploadQueue(Path(a.outbox).with_name('image_uploads.sqlite'), up), a.edge_id
        print(f'[image] upload: Azure Blob via IoT Hub file upload ({uploads.pending()} waiting)', flush=True)

    def emit(t_ns, hr, co, cycle_id, disk, data):
        ev = deriver._event('image', t_ns, hr, co, **data)
        ev['cycle_id'], ev['disk'] = cycle_id, disk
        outbox.add([ev], topic)
        stats['events'] += 1
        m = data.get('model') or {}
        print(f'  #{ev["seq"]:<6d} {ev["ts_edge"][11:23]} image           step {ev["step"]!s:>3} '
              f'{cycle_id}  wafer {disk}  {data["bytes"]} B  {data["capture_ms"]} ms'
              f'{"  AI: " + m["label"] + " " + str(m["confidence"]) if m else ""}', flush=True)

    print(f'[image] camera {a.camera_url} -> {out}', flush=True)
    return ImageCapture(a.camera_url, out, a.edge_id, device_prefix=prefix, model=model, uploads=uploads, emit=emit)


def main():
    a = parse()
    logging.getLogger('pymodbus').setLevel(logging.CRITICAL)    # the edge reports PLC loss itself
    schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
    validator = jsonschema.Draft202012Validator(schema)
    outbox = Outbox(a.outbox, a.edge_id, validator)
    if a.requeue:
        print(f'requeued {outbox.requeue(*a.requeue)} outbox rows for resending', flush=True)
    deriver = Deriver(a.edge_id, a.run_id, 'modbus_poll', a.poll_ms, cycle_no_start=outbox.max_cycle_no(a.run_id))
    plc = ReadOnlyModbus(a.plc_host, a.plc_port, timeout=1.0)
    topic_events = f'{PREFIX}/plc/events'
    stats = {'polls': 0, 'poll_errors': 0, 'events': 0, 'started': now_iso()}
    camera = setup_images(a, deriver, outbox, topic_events, stats) if a.camera_url else None
    plc_online = {'v': False}

    def status(online=True, reason=None):
        s = {'edge_id': a.edge_id, 'online': online, 'ts': now_iso(), 'run_id': a.run_id, 'version': VERSION,
             'plc': {'host': a.plc_host, 'port': a.plc_port, 'online': plc_online['v'], 'poll_ms': a.poll_ms},
             'outbox': outbox.stats(), 'polls': stats['polls'], 'events': stats['events'],
             'throttled': bool(pub and pub.killed)}
        if reason:
            s['reason'] = reason
        return s

    pub = None
    if a.broker != 'none':
        pub = Publisher(a, outbox, status)
        threading.Thread(target=pub.run, name='publisher', daemon=True).start()

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if a.drain_only:
        if not pub:
            sys.exit('--drain-only needs a broker')
        print(f'{VERSION}: {a.edge_id} drain only: outbox {a.outbox} {outbox.stats()} -> '
              f'{a.broker_host}:{a.broker_port}', flush=True)
        t_stop = time.monotonic() + a.duration if a.duration else None
        while not stop.is_set() and outbox.stats()['pending'] and not (t_stop and time.monotonic() >= t_stop):
            stop.wait(2)
            o = outbox.stats()
            print(f'[edge] published {pub.counts["published"]}, acked {pub.counts["acked"]}; '
                  f'outbox pending {o["pending"]}', flush=True)
        pub.shutdown()
        print(f'outbox at exit: {outbox.stats()}', flush=True)
        outbox.close()
        return
    print(f'{VERSION}: {a.edge_id} run {a.run_id}; PLC {a.plc_host}:{a.plc_port} every {a.poll_ms:.0f} ms '
          f'(read-only: FC01/FC03); outbox {a.outbox} {outbox.stats()}; broker '
          f'{a.broker if a.broker == "none" else f"{a.broker_host}:{a.broker_port}"}', flush=True)
    raw, raw_prev = None, [None]
    if a.raw_log:
        Path(a.raw_log).parent.mkdir(parents=True, exist_ok=True)
        raw = open(a.raw_log, 'a', encoding='utf-8', buffering=1)
    connected = False
    period = a.poll_ms / 1000.0
    next_t = time.monotonic()
    next_report = time.monotonic() + 10
    t_stop = time.monotonic() + a.duration if a.duration else None
    while not stop.is_set():
        if t_stop and time.monotonic() >= t_stop:
            break
        if not connected:
            connected = plc.connect()
        events = []
        if connected:
            try:
                t_send = time.time_ns()
                hr, co = plc.snapshot()
                t = time.time_ns()
                stats['polls'] += 1
                if not plc_online['v'] and plc.missing:
                    print(f'[plc] not mapped on this PLC (left out): {", ".join(plc.missing)}', flush=True)
                plc_online['v'] = True
                events = deriver.update(t, hr, co)
                for ev in events:
                    if ev['kind'] in ('edge_start', 'source_restored'):
                        ev['data']['unmapped_registers'] = list(plc.missing)
                if camera:
                    camera.maybe_trigger(t, hr, co, a.run_id, deriver.cycle_id, deriver.disk)
                if raw and (hr, co) != raw_prev[0]:
                    raw.write(json.dumps({'t_send': t_send, 't_recv': t, 'hr': hr, 'co': co},
                                         separators=(',', ':')) + '\n')
                    raw_prev[0] = (hr, co)
            except READ_ERRORS as e:
                stats['poll_errors'] += 1
                plc_online['v'] = False
                events = deriver.source_lost(time.time_ns(), e)
                plc.close()
                connected = False
        else:
            plc_online['v'] = False
            events = deriver.source_lost(time.time_ns(), 'cannot connect')
        if events:
            outbox.add(events, topic_events)
            stats['events'] += len(events)
            if pub:
                hr_, co_ = deriver.prev if deriver.prev else ({}, {})
                pub.set_state({'edge_id': a.edge_id, 'ts_edge': events[-1]['ts_edge'],
                               'online': plc_online['v'], 'cycle_id': deriver.cycle_id, 'disk': deriver.disk,
                               'step': hr_.get('step'), 'step_name': STEP_NAMES.get(hr_.get('step')),
                               'e10': e10_state(hr_ or None, plc_online['v']),
                               'fault_code': hr_.get('fault_code'), 'fault_text': FAULT_TEXT.get(hr_.get('fault_code')),
                               'pass_count': hr_.get('pass_count'), 'reject_count': hr_.get('reject_count'),
                               'last_seq': events[-1]['seq']})
            if not a.quiet:
                for ev in events:
                    d = ev['data']
                    extra = {k: d[k] for k in ('from_step', 'to_step', 'inferred_skipped', 'code', 'text', 'result_name',
                                               'result', 'duration_s', 'down_s', 'yellow_level') if k in d}
                    print(f'  #{ev["seq"]:<6d} {ev["ts_edge"][11:23]} {ev["kind"]:15s} step {ev["step"]!s:>3} '
                          f'{ev["e10"]:16s} {ev["cycle_id"] or "-"}  {extra}', flush=True)
        if time.monotonic() >= next_report:
            next_report = time.monotonic() + 10
            o = outbox.stats()
            mq = '' if not pub else (f'mqtt {"up" if pub.connected else "DOWN"}, published {pub.counts["published"]}, '
                                     f'acked {pub.counts["acked"]}{", THROTTLED" if pub.killed else ""}; ')
            print(f'[edge] polls {stats["polls"]} (errors {stats["poll_errors"]}), events {stats["events"]}; {mq}'
                  f'outbox pending {o["pending"]}, last seq {o["last_seq"]}', flush=True)
        next_t += period
        delay = next_t - time.monotonic()
        if delay > 0:
            stop.wait(delay)
        else:
            next_t = time.monotonic()
    print('stopping...', flush=True)
    if pub:
        pub.shutdown()
    plc.close()
    if raw:
        raw.close()
    print(f'outbox at exit: {outbox.stats()}', flush=True)
    outbox.close()


if __name__ == '__main__':
    main()
