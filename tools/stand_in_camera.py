#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
A stand-in for the inspection camera, for testing the wafer-image pipeline without the bench.

    python tools/stand_in_camera.py                       # http://127.0.0.1:8080/snapshot.jpg, reads 127.0.0.1:5020

It serves /snapshot.jpg like the cell's vision service, and draws a SYNTHETIC frame (labelled as such on
the image): an empty belt, or, while the simulated PLC has a wafer at the inspection stop (steps 7-9), a
wafer with the tape colour the simulator holds (plc_sim.py register 400100: 1 blue, 2 green, 0 none; with
sim/fake_plc.py the Vision_Result register is used once it is set). It only READS the simulator, and it never
pretends to be a photo: real images come from the bench (docs/VALIDATION.md).
"""
import argparse
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pymodbus.client import ModbusTcpClient          # noqa: E402

TAPE_BGR = {1: (205, 110, 25), 2: (60, 175, 70)}     # blue, green (BGR)
STOP_XY, RADIUS = (330, 255), 190                    # where a wafer at the inspection stop appears in the real 640x480 frame


def render(step, tape, seed=0):
    rng = np.random.default_rng(seed)
    img = np.full((480, 640, 3), 45, np.uint8)                                  # dark belt
    img[:, 140:520] = 30
    img = cv2.add(img, rng.integers(0, 8, img.shape, dtype=np.uint8))
    if step in (7, 8, 9):
        cx, cy = STOP_XY[0] + int(rng.integers(-6, 7)), STOP_XY[1] + int(rng.integers(-6, 7))
        cv2.circle(img, (cx, cy), RADIUS, (205, 205, 210), -1, cv2.LINE_AA)    # wafer
        for d in range(-RADIUS, RADIUS, 22):                                   # die grid
            cv2.line(img, (cx + d, cy - RADIUS), (cx + d, cy + RADIUS), (175, 175, 180), 1)
            cv2.line(img, (cx - RADIUS, cy + d), (cx + RADIUS, cy + d), (175, 175, 180), 1)
        mask = np.zeros(img.shape[:2], np.uint8)
        cv2.circle(mask, (cx, cy), RADIUS, 255, -1)
        img[mask == 0] = cv2.add(np.full((480, 640, 3), 45, np.uint8),
                                 rng.integers(0, 8, (480, 640, 3), dtype=np.uint8))[mask == 0]
        if tape in TAPE_BGR:                                                   # an H of tape, as on the real wafers
            c = TAPE_BGR[tape]
            cv2.rectangle(img, (cx - 120, cy - 110), (cx - 70, cy + 110), c, -1)
            cv2.rectangle(img, (cx + 70, cy - 110), (cx + 120, cy + 110), c, -1)
            cv2.rectangle(img, (cx - 70, cy - 25), (cx + 70, cy + 25), c, -1)
    cv2.rectangle(img, (0, 0), (640, 30), (20, 20, 20), -1)
    cv2.putText(img, 'SYNTHETIC test image (stand-in camera, not a photo)', (10, 21),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 255), 1, cv2.LINE_AA)
    return img


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=8080)
    ap.add_argument('--plc-host', default='127.0.0.1')
    ap.add_argument('--plc-port', type=int, default=5020)
    a = ap.parse_args()
    if a.plc_host not in ('127.0.0.1', 'localhost'):
        sys.exit('the stand-in camera only reads a simulator on this computer')
    plc = ModbusTcpClient(a.plc_host, port=a.plc_port, timeout=1)
    lock, n = threading.Lock(), [0]

    def frame():
        with lock:
            if not plc.connected:
                plc.connect()
            step = tape = 0
            try:
                r = plc.read_holding_registers(30, count=1)
                step = 0 if r.isError() else r.registers[0]
                t = plc.read_holding_registers(99, count=1)               # plc_sim.py's 400100 (sim only)
                if t.isError():
                    t = plc.read_holding_registers(40, count=1)           # fake_plc.py: Vision_Result
                tape = 0 if t.isError() else t.registers[0]
            except Exception:
                plc.close()
            n[0] += 1
        ok, jpg = cv2.imencode('.jpg', render(step, tape, seed=n[0]), [cv2.IMWRITE_JPEG_QUALITY, 85])
        return jpg.tobytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if not self.path.startswith('/snapshot'):
                self.send_error(404, 'use /snapshot.jpg')
                return
            body = frame()
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    print(f'stand-in camera: http://127.0.0.1:{a.port}/snapshot.jpg (SYNTHETIC frames from {a.plc_host}:{a.plc_port})',
          flush=True)
    ThreadingHTTPServer(('127.0.0.1', a.port), Handler).serve_forever()


if __name__ == '__main__':
    main()
