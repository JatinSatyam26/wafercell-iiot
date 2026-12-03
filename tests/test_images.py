# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""Wafer images: when the edge captures, what it records, how it uploads through IoT Hub, and the cloud view."""
import hashlib
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from edge.image_capture import ImageCapture, IoTHubFileUpload, UploadQueue, blob_name

cv2 = pytest.importorskip('cv2')
np = pytest.importorskip('numpy')


def jpeg(colour=(205, 110, 25)):
    img = np.full((480, 640, 3), 40, np.uint8)
    cv2.circle(img, (330, 255), 190, (205, 205, 210), -1)
    cv2.rectangle(img, (260, 200), (400, 310), colour, -1)
    return cv2.imencode('.jpg', img)[1].tobytes()


@pytest.fixture
def camera():
    """A local /snapshot.jpg like the cell's vision service; .frames counts requests."""
    body = jpeg()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            srv.frames += 1
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
    srv.frames, srv.body = 0, body
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


class FakeModel:
    def classify(self, img):
        assert img.shape == (480, 640, 3)
        return {'label': 'blue', 'vision_result': 1, 'confidence': 0.91, 'probs': {'blue': 0.91, 'green': 0.05,
                'none': 0.04}, 'model': 'tape_cls.onnx', 'model_sha256': 'e9948b62fd4a'}


def collect(cap, n, timeout=5):
    t_end = time.monotonic() + timeout
    while len(cap.got) < n and time.monotonic() < t_end:
        time.sleep(0.02)
    return cap.got


def make(camera, tmp_path, **kw):
    got = []
    cap = ImageCapture(f'http://127.0.0.1:{camera.server_port}/snapshot.jpg', tmp_path, 'edge01',
                       emit=lambda t, hr, co, cyc, disk, data: got.append((cyc, disk, data)), **kw)
    cap.got = got
    return cap


def test_blob_name():
    assert blob_name('bench3-2026-12-01', 'bench3-2026-12-01-c0010', 2) == 'bench3-2026-12-01/c0010-w2.jpg'


def test_one_capture_per_wafer_only_at_the_inspection_stop(camera, tmp_path):
    cap = make(camera, tmp_path)
    run, cyc = 'r', 'r-c0001'
    assert not cap.maybe_trigger(0, {'step': 6}, {}, run, cyc, 1)       # still travelling
    assert cap.maybe_trigger(1, {'step': 7}, {}, run, cyc, 1)            # under the camera
    assert not cap.maybe_trigger(2, {'step': 7}, {}, run, cyc, 1)        # same wafer: once
    assert not cap.maybe_trigger(3, {'step': 8}, {}, run, cyc, 1)
    assert cap.maybe_trigger(4, {'step': 9}, {}, run, cyc, 2)            # step 7 missed: 8/9 still trigger
    assert not cap.maybe_trigger(5, {'step': 7}, {}, run, None, 1)       # not in a cycle: nothing
    assert len(collect(cap, 2)) == 2 and camera.frames == 2


def test_capture_records_hash_size_model_and_blob(camera, tmp_path):
    cap = make(camera, tmp_path, model=FakeModel(), device_prefix='edge01')
    cap.maybe_trigger(1, {'step': 7}, {}, 'run', 'run-c0003', 1)
    (cyc, disk, d), = collect(cap, 1)
    assert (cyc, disk) == ('run-c0003', 1)
    assert d['sha256'] == hashlib.sha256(camera.body).hexdigest() and d['bytes'] == len(camera.body)
    assert (d['width'], d['height']) == (640, 480) and d['trigger_step'] == 7
    assert d['blob'] == 'edge01/run/c0003-w1.jpg' and d['model']['label'] == 'blue'
    assert (tmp_path / d['file']).read_bytes() == camera.body


def test_image_event_is_schema_valid(camera, tmp_path, validator):
    from wafercell.derive import Deriver
    cap = make(camera, tmp_path, model=FakeModel(), device_prefix='edge01')
    cap.maybe_trigger(1, {'step': 7}, {}, 'run', 'run-c0001', 1)
    (_, _, d), = collect(cap, 1)
    hr = {'step': 7, 'fault_code': 0}
    ev = Deriver('edge01', 'run')._event('image', 1, hr, {}, **d)
    ev.update(seq=1, cycle_id='run-c0001', disk=1)
    validator.validate(ev)


def test_no_camera_does_not_break_anything(tmp_path):
    got = []
    cap = ImageCapture('http://127.0.0.1:9/snapshot.jpg', tmp_path, 'edge01', timeout=0.5,
                       emit=lambda *a: got.append(a))
    cap.maybe_trigger(1, {'step': 7}, {}, 'run', 'run-c0001', 1)
    t_end = time.monotonic() + 5
    while cap.counts['failed'] == 0 and time.monotonic() < t_end:
        time.sleep(0.05)
    assert cap.counts == {'captured': 0, 'failed': 1} and got == []


class FakeResponse(io.BytesIO):
    def __init__(self, body=b'', status=200):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_iot_hub_file_upload_protocol(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append((req.get_method(), req.full_url, dict(req.header_items()), req.data))
        if req.full_url.startswith('https://hub.example/devices/edge01/files?'):
            return FakeResponse(json.dumps({'correlationId': 'c1', 'hostName': 'acct.blob.core.windows.net',
                                            'containerName': 'wafer-images', 'blobName': 'edge01/run/c0001-w1.jpg',
                                            'sasToken': '?sv=x&sig=y'}).encode())
        if req.get_method() == 'PUT':
            return FakeResponse(status=201)
        return FakeResponse()
    monkeypatch.setattr('urllib.request.urlopen', fake_urlopen)
    up = IoTHubFileUpload('hub.example', 'edge01', lambda: 'SharedAccessSignature sr=x')
    assert up.upload(b'\xff\xd8jpeg', 'run/c0001-w1.jpg') == 'edge01/run/c0001-w1.jpg'
    (m1, u1, h1, b1), (m2, u2, h2, b2), (m3, u3, h3, b3) = calls
    assert m1 == 'POST' and json.loads(b1) == {'blobName': 'run/c0001-w1.jpg'} and h1['Authorization']
    assert m2 == 'PUT' and u2 == 'https://acct.blob.core.windows.net/wafer-images/edge01/run/c0001-w1.jpg?sv=x&sig=y'
    assert h2['X-ms-blob-type'] == 'BlockBlob' and 'Authorization' not in h2 and b2 == b'\xff\xd8jpeg'
    assert m3 == 'POST' and u3.startswith('https://hub.example/devices/edge01/files/notifications?')
    assert json.loads(b3) == {'correlationId': 'c1', 'isSuccess': True, 'statusCode': 201, 'statusDescription': 'uploaded'}


def test_upload_queue_retries_until_done(tmp_path):
    f = tmp_path / 'a.jpg'
    f.write_bytes(b'\xff\xd8x')
    tries = []

    class Flaky:
        def upload(self, data, name):
            tries.append(name)
            if len(tries) == 1:
                raise OSError('network down')
            return 'edge01/' + name
    q = UploadQueue(tmp_path / 'uploads.sqlite', Flaky(), retry_s=0.1)
    q.add('run/c0001-w1.jpg', f)
    t_end = time.monotonic() + 5
    while q.pending() and time.monotonic() < t_end:
        time.sleep(0.05)
    q.close()
    assert q.pending() == 0 and tries == ['run/c0001-w1.jpg'] * 2 and q.counts == {'uploaded': 1, 'failed_tries': 1}


def test_stand_in_camera_draws_the_tape_colour_and_says_it_is_synthetic():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
    from stand_in_camera import render
    hsv = cv2.cvtColor(render(7, 1), cv2.COLOR_BGR2HSV)
    blue = cv2.inRange(hsv, (97, 120, 120), (125, 255, 255)).sum() / 255
    assert blue > 4000                                             # enough tape for the cell's own colour check
    assert cv2.inRange(cv2.cvtColor(render(0, 1), cv2.COLOR_BGR2HSV), (97, 120, 120), (125, 255, 255)).sum() == 0


def test_wafer_images_view_flags_disagreement_and_low_confidence(pg, bench3_events):
    from test_data_and_sql import load
    load(pg, bench3_events)
    base = next(e for e in bench3_events if e['kind'] == 'inspection' and e['cycle_id'].endswith('c0010'))

    def image(seq, disk, label, result, conf):
        ev = json.loads(json.dumps(base))
        ev.update(seq=seq, kind='image', disk=disk)
        ev['data'] = {'blob': f'edge01/x/c0010-w{disk}.jpg', 'sha256': 'ab' * 32, 'bytes': 1, 'trigger_step': 7,
                      'model': {'label': label, 'vision_result': result, 'confidence': conf}}
        return ev
    load(pg, [image(1001, 1, 'blue', 1, 0.95),          # wafer 1 passed: AI agrees, confident
              image(1002, 2, 'blue', 1, 0.62)])         # wafer 2 was rejected: AI disagrees and is unsure
    rows = pg.execute('SELECT disk, plc_result, ai_label, agree, needs_review FROM cell.wafer_images '
                      "WHERE cycle_id LIKE '%c0010' ORDER BY disk").fetchall()
    assert rows == [(1, 1, 'blue', True, False), (2, 2, 'blue', False, True)]
