# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Wafer images at the edge: one camera frame per wafer, the moment the PLC has it under the inspection camera.

    edge_node.py ... --camera-url http://127.0.0.1:8080/snapshot.jpg --image-model <tape_cls.onnx>

What happens per wafer (in background threads, so polling never waits):
  1. trigger   the PLC step reaches 7 (inspection), or 8 / 9 if step 7 was shorter than a poll; once per wafer
  2. capture   HTTP GET of the camera's /snapshot.jpg (the cell's vision service; nothing is sent to the PLC)
  3. store     the JPEG is kept on disk and hashed (SHA-256), so the cloud copy can be checked byte for byte
  4. edge AI   the Isaac-Sim-trained tape model classifies the frame (label, confidence, class probabilities)
  5. event     an 'image' event (cycle, wafer, file, blob, hash, size, model answer) goes through the normal
               outbox, so it reaches the cloud database exactly like every other event
  6. upload    the JPEG goes to Azure Blob Storage through Azure IoT Hub's file-upload feature, with the
               device's own identity: the hub issues a short-lived upload link for its linked private
               container, the edge PUTs the file, then reports the result. Uploads are queued in SQLite and
               retried, so an Internet outage only delays them.
The PLC's own verdict comes from the cell's colour check, not from this module; the cloud joins the two.
"""
import hashlib
import json
import queue
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

AZURE_API = '2021-04-12'
TRIGGER_STEPS = (7, 8, 9)            # 7 inspection; 8 / 9 the Pro 600 is about to sort (wafer still under the camera)


def blob_name(run_id, cycle_id, disk):
    """Name requested from the hub; the hub stores it under '<device id>/'."""
    short = cycle_id.rsplit('-', 1)[-1] if cycle_id else 'nocycle'
    return f'{run_id}/{short}-w{disk}.jpg'


class IoTHubFileUpload:
    """Azure IoT Hub file upload over HTTPS with the device's SAS token (no storage credential on the edge)."""

    def __init__(self, host, device_id, token_fn, timeout=20.0):
        self.host, self.device_id, self.token_fn, self.timeout = host, device_id, token_fn, timeout

    def _json(self, method, url, body, auth=True):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method=method,
                                     headers={'Content-Type': 'application/json',
                                              **({'Authorization': self.token_fn()} if auth else {})})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}

    def upload(self, data, name, content_type='image/jpeg'):
        base = f'https://{self.host}/devices/{self.device_id}/files'
        info = self._json('POST', f'{base}?api-version={AZURE_API}', {'blobName': name})
        ok, code, why = False, 0, ''
        try:
            put = urllib.request.Request(
                f"https://{info['hostName']}/{info['containerName']}/{info['blobName']}{info['sasToken']}",
                data=data, method='PUT', headers={'x-ms-blob-type': 'BlockBlob', 'Content-Type': content_type})
            with urllib.request.urlopen(put, timeout=self.timeout) as r:
                ok, code, why = r.status in (200, 201), r.status, 'uploaded'
        except urllib.error.HTTPError as e:
            code, why = e.code, str(e.reason)[:100]
        finally:                                     # always close the hub's upload session
            self._json('POST', f'{base}/notifications?api-version={AZURE_API}',
                       {'correlationId': info['correlationId'], 'isSuccess': ok, 'statusCode': code or 500,
                        'statusDescription': why or 'failed'})
        if not ok:
            raise RuntimeError(f'blob PUT failed: {code} {why}')
        return info['blobName']                      # '<device id>/<name>'


class UploadQueue:
    """Persistent queue of files to upload (SQLite next to the outbox); a thread retries until each is done."""

    def __init__(self, path, uploader, retry_s=15.0):
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS uploads (name TEXT PRIMARY KEY, file TEXT NOT NULL, '
                        'added_ns INTEGER NOT NULL, done_ns INTEGER, tries INTEGER DEFAULT 0, last_error TEXT)')
        self.lock = threading.Lock()
        self.uploader, self.retry_s = uploader, retry_s
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.counts = {'uploaded': 0, 'failed_tries': 0}
        threading.Thread(target=self._run, name='image-upload', daemon=True).start()

    def add(self, name, file):
        with self.lock:
            self.db.execute('INSERT OR IGNORE INTO uploads (name, file, added_ns) VALUES (?, ?, ?)',
                            (name, str(file), time.time_ns()))
        self.wake.set()

    def pending(self):
        with self.lock:
            return self.db.execute('SELECT count(*) FROM uploads WHERE done_ns IS NULL').fetchone()[0]

    def _run(self):
        while not self.stop.is_set():
            with self.lock:
                rows = self.db.execute('SELECT name, file FROM uploads WHERE done_ns IS NULL ORDER BY added_ns '
                                       'LIMIT 20').fetchall()
            for name, file in rows:
                try:
                    self.uploader.upload(Path(file).read_bytes(), name)
                    with self.lock:
                        self.db.execute('UPDATE uploads SET done_ns = ?, tries = tries + 1, last_error = NULL '
                                        'WHERE name = ?', (time.time_ns(), name))
                    self.counts['uploaded'] += 1
                except Exception as e:                   # network down, hub throttling: keep it and retry later
                    self.counts['failed_tries'] += 1
                    with self.lock:
                        self.db.execute('UPDATE uploads SET tries = tries + 1, last_error = ? WHERE name = ?',
                                        (f'{type(e).__name__}: {e}'[:300], name))
                    print(f'[image] upload of {name} failed ({type(e).__name__}: {str(e)[:120]}); will retry',
                          flush=True)
                    break
            self.wake.wait(self.retry_s if rows else 60)
            self.wake.clear()

    def close(self):
        self.stop.set()
        self.wake.set()


class ImageCapture:
    """Decides when to capture (once per wafer), and does the capture/store/classify work off the poll loop."""

    def __init__(self, camera_url, out_dir, edge_id, device_prefix=None, model=None, uploads=None, emit=None,
                 timeout=2.0):
        self.camera_url, self.out_dir, self.edge_id = camera_url, Path(out_dir), edge_id
        self.device_prefix = device_prefix               # what the hub puts before the blob name (device id)
        self.model, self.uploads, self.emit, self.timeout = model, uploads, emit, timeout
        self.done = set()                                # (cycle_id, disk) already captured
        self.q = queue.Queue()
        self.counts = {'captured': 0, 'failed': 0}
        threading.Thread(target=self._run, name='image-capture', daemon=True).start()

    def maybe_trigger(self, t_ns, hr, co, run_id, cycle_id, disk):
        """Called by the poll loop with every good snapshot; cheap. True if a capture was queued."""
        if not cycle_id or not disk or hr.get('step') not in TRIGGER_STEPS or (cycle_id, disk) in self.done:
            return False
        self.done.add((cycle_id, disk))
        self.q.put((t_ns, dict(hr), dict(co), run_id, cycle_id, disk))
        return True

    def grab(self):
        t0 = time.monotonic()
        with urllib.request.urlopen(self.camera_url, timeout=self.timeout) as r:
            data = r.read()
        if data[:2] != b'\xff\xd8':
            raise ValueError('the camera did not return a JPEG')
        return data, round((time.monotonic() - t0) * 1000, 1)

    def _run(self):
        while True:
            t_ns, hr, co, run_id, cycle_id, disk = self.q.get()
            try:
                self.emit(t_ns, hr, co, cycle_id, disk, self.capture(run_id, cycle_id, disk, hr['step']))
                self.counts['captured'] += 1
            except Exception as e:                       # no camera, bad frame: the cycle data is unaffected
                self.counts['failed'] += 1
                print(f'[image] no image for {cycle_id} wafer {disk}: {type(e).__name__}: {str(e)[:150]}', flush=True)

    def capture(self, run_id, cycle_id, disk, step):
        jpg, ms = self.grab()
        name = blob_name(run_id, cycle_id, disk)
        path = self.out_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpg)
        data = {'trigger_step': step, 'file': name, 'bytes': len(jpg), 'sha256': hashlib.sha256(jpg).hexdigest(),
                'capture_ms': ms, 'blob': f'{self.device_prefix}/{name}' if self.device_prefix else None,
                'model': None}
        try:
            import cv2
            import numpy as np
            img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            data['height'], data['width'] = int(img.shape[0]), int(img.shape[1])
            if self.model:
                data['model'] = self.model.classify(img)
        except ImportError:
            pass                                         # no OpenCV: keep the image, skip size and model
        if self.uploads and data['blob']:
            self.uploads.add(name, path)
        return data
