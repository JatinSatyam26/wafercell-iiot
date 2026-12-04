# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""Read-only client, outbox, Azure device token and topic, and the ingestor's checks (no network, no cloud)."""
import base64
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote

import pytest

from wafercell.modbus_ro import ReadOnlyModbus


def test_the_modbus_client_has_no_way_to_write():
    public = [n for n in dir(ReadOnlyModbus) if not n.startswith('_')]
    assert public == ['close', 'connect', 'probe', 'read_coils', 'read_holding_registers', 'snapshot']
    assert not [n for n in public if 'write' in n.lower()]


@pytest.fixture
def outbox(tmp_path, validator):
    from edge.edge_node import Outbox
    box = Outbox(str(tmp_path / 'outbox.sqlite'), 'edge01', validator)
    yield box
    box.close()


def test_outbox_numbers_validates_and_acks(outbox, bench3_events):
    evs = [dict(e) for e in bench3_events[:5]]
    outbox.add(evs, 'asu/poly/rsil/wafercell/plc/events')
    assert [e['seq'] for e in evs] == [1, 2, 3, 4, 5]
    assert [r[0] for r in outbox.pending(0, 10)] == [1, 2, 3, 4, 5]
    outbox.ack(1)
    outbox.ack(2)
    assert outbox.stats() == {'pending': 3, 'last_seq': 5, 'last_acked': 2}
    assert outbox.requeue(1, 2) == 2
    assert outbox.first_pending() == 1


def test_outbox_rejects_an_invalid_event_and_stores_nothing(outbox, bench3_events):
    bad = dict(bench3_events[0], kind='not-a-kind')
    with pytest.raises(Exception):
        outbox.add([dict(bench3_events[1]), bad], 'topic')
    assert outbox.stats()['last_seq'] == 0           # the whole batch rolled back


def test_outbox_remembers_the_run_cycle_numbers(outbox, bench3_events):
    run = [dict(e) for e in bench3_events if e['run_id'] == 'bench3-2026-12-01']
    outbox.add(run, 'topic')
    assert outbox.max_cycle_no('bench3-2026-12-01') == 10
    assert outbox.max_cycle_no('another-run') == 0


def test_azure_sas_token_is_signed_with_the_device_key(monkeypatch):
    from edge.edge_node import azure_sas
    key = base64.b64encode(b'k' * 32).decode()
    monkeypatch.setattr(time, 'time', lambda: 1_800_000_000)
    tok = azure_sas('hub.azure-devices.net', 'edge01', key, ttl_s=3600)
    assert tok.startswith('SharedAccessSignature ')
    q = parse_qs(tok.split(' ', 1)[1])
    assert unquote(q['sr'][0]) == 'hub.azure-devices.net/devices/edge01' and q['se'][0] == '1800003600'
    to_sign = 'hub.azure-devices.net%2Fdevices%2Fedge01\n1800003600'          # url-encoded resource, newline, expiry
    expect = base64.b64encode(hmac.new(b'k' * 32, to_sign.encode(), hashlib.sha256).digest()).decode()
    assert q['sig'][0] == expect


def test_azure_topic_carries_the_isa95_topic_as_a_property():
    from edge.edge_node import Publisher
    pub = SimpleNamespace(azure=True, a=SimpleNamespace(edge_id='edge01'))
    wire = Publisher.wire(pub, 'asu/poly/rsil/wafercell/plc/events')
    assert wire.startswith('devices/edge01/messages/events/')
    props = parse_qs(wire.split('/events/', 1)[1])
    assert props['uns'] == ['asu/poly/rsil/wafercell/plc/events'] and props['$.ct'] == ['application/json']
    local = SimpleNamespace(azure=False, a=SimpleNamespace(edge_id='edge01'))
    assert Publisher.wire(local, 'x/y') == 'x/y'


class FakeCursor:
    def __init__(self, log):
        self.log, self.rowcount = log, 1

    def execute(self, q, params=None):
        self.log.append((q.split()[0:3], params))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeConn:
    def __init__(self):
        self.log = []

    def cursor(self):
        return FakeCursor(self.log)

    def commit(self):
        pass


@pytest.fixture
def ingestor(monkeypatch):
    from cloud.cloud_ingest import Ingestor
    ing = Ingestor(SimpleNamespace(broker='azure', mqtt_version=None))
    conn = FakeConn()
    monkeypatch.setattr(ing, 'db', lambda: conn)
    return ing, conn


def test_ingest_stores_a_valid_event(ingestor, bench3_events):
    from cloud.cloud_ingest import Msg, TOPIC_EVENTS
    ing, conn = ingestor
    ing.write_batch([Msg(TOPIC_EVENTS, json.dumps(bench3_events[0]).encode(), 'edge01')])
    assert ing.stats['inserted'] == 1 and ing.stats['rejected'] == 0


def test_ingest_rejects_an_event_sent_by_another_device(ingestor, bench3_events):
    from cloud.cloud_ingest import Msg, TOPIC_EVENTS
    ing, conn = ingestor
    ing.write_batch([Msg(TOPIC_EVENTS, json.dumps(bench3_events[0]).encode(), 'sim01')])   # payload says edge01
    assert ing.stats['inserted'] == 0 and ing.stats['rejected'] == 1


def test_ingest_stores_a_plain_mqtt_message(ingestor, bench3_events):
    """--broker local / emqx deliver paho MQTTMessage objects, which carry no device id (only Azure does)."""
    import paho.mqtt.client as mqtt
    from cloud.cloud_ingest import TOPIC_EVENTS
    ing, conn = ingestor
    m = mqtt.MQTTMessage(topic=TOPIC_EVENTS.encode())
    m.payload = json.dumps(bench3_events[0]).encode()
    ing.write_batch([m])
    assert ing.stats['inserted'] == 1 and ing.stats['rejected'] == 0


def test_ingest_rejects_bad_json_and_schema_failures(ingestor, bench3_events):
    from cloud.cloud_ingest import Msg, TOPIC_EVENTS
    ing, conn = ingestor
    broken = dict(bench3_events[0])
    del broken['seq']
    ing.write_batch([Msg(TOPIC_EVENTS, b'{not json', 'edge01'),
                     Msg(TOPIC_EVENTS, json.dumps(broken).encode(), 'edge01')])
    assert ing.stats['inserted'] == 0 and ing.stats['rejected'] == 2


def test_published_files_keep_their_seq_gap_included(tmp_path, bench3_events, bench3_dec3_events):
    """tools/jsonl_to_outbox.py: re-sending the published files keeps every seq (1-180, then 192-515), so a
    database loaded from them matches the published files and Neon row for row."""
    import subprocess
    import sqlite3
    import sys
    from conftest import ROOT
    days = [ROOT / 'data' / 'bench3' / d / 'events.jsonl' for d in ('2026-11-30', '2026-12-01', '2026-12-03')]
    out = tmp_path / 'events.sqlite'
    r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'jsonl_to_outbox.py'), '--out', str(out), *map(str, days)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    db = sqlite3.connect(out)
    seqs = [s for (s,) in db.execute('SELECT seq FROM outbox ORDER BY seq')]
    payload_seqs = [json.loads(p)['seq'] for (p,) in db.execute('SELECT payload FROM outbox ORDER BY seq')]
    db.close()
    assert seqs == payload_seqs == [e['seq'] for e in bench3_events + bench3_dec3_events]
    assert seqs[179:181] == [180, 192]
    # out of order is refused, and no half-written outbox is left behind
    out2 = tmp_path / 'wrong.sqlite'
    r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'jsonl_to_outbox.py'), '--out', str(out2),
                        str(days[2]), str(days[0])], capture_output=True, text=True)
    assert r.returncode != 0 and 'date order' in r.stderr and not out2.exists()


def test_keep_seq_refuses_a_seq_that_is_not_higher(outbox, bench3_events):
    evs = [dict(e) for e in bench3_events[:3]]
    outbox.add(evs, 'topic', keep_seq=True)
    with pytest.raises(ValueError):
        outbox.add([dict(bench3_events[1])], 'topic', keep_seq=True)
    assert outbox.stats()['last_seq'] == 3
