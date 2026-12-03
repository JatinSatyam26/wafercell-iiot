# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The Isaac-Sim-trained tape classifier (ResNet-18, ONNX) used at the edge on each wafer image.

Same model and preprocessing as the Vision AI viewer at the bench (from the author's wafer-cell twin project):
input 'image' float32 RGB in [0, 1], (N, 3, 224, 224), ImageNet normalisation inside the graph; output
'logits' (N, 3) in CLASSES order. The whole camera frame is centre-cropped to a square and resized.
It was trained on Isaac Sim images only. At the bench it decides nothing: the cell's own colour check
(vision_core.py) writes the PLC's verdict, and this model's answer is recorded next to it.
Needs numpy, opencv-python(-headless) and onnxruntime (requirements-vision.txt).
"""
import hashlib
from pathlib import Path

CLASSES = ['blue', 'green', 'none']
VISION_RESULT = {'blue': 1, 'green': 2, 'none': 3}      # the PLC's Vision_Result codes
SIZE = 224


def preprocess(bgr, size=SIZE):
    import cv2
    import numpy as np
    h, w = bgr.shape[:2]
    s = min(h, w)
    y0, x0 = (h - s) // 2, (w - s) // 2
    img = cv2.resize(bgr[y0:y0 + s, x0:x0 + s], (size, size), interpolation=cv2.INTER_AREA)
    return (img[..., ::-1].astype(np.float32) / 255.0).transpose(2, 0, 1)[None].copy()


def softmax(z):
    import numpy as np
    z = np.asarray(z, np.float64)
    z = z - z.max(-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(-1, keepdims=True)


class TapeModel:
    def __init__(self, onnx_path):
        import onnxruntime as ort
        self.path = Path(onnx_path)
        self.sha256 = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.sess = ort.InferenceSession(str(self.path), providers=['CPUExecutionProvider'])
        self.inp = self.sess.get_inputs()[0].name

    def classify(self, bgr):
        """-> {'label', 'vision_result', 'confidence', 'probs': {class: p}, 'model': name, 'model_sha256': 12 hex}"""
        p = softmax(self.sess.run(None, {self.inp: preprocess(bgr)})[0])[0]
        k = int(p.argmax())
        return {'label': CLASSES[k], 'vision_result': VISION_RESULT[CLASSES[k]], 'confidence': round(float(p[k]), 4),
                'probs': {c: round(float(v), 4) for c, v in zip(CLASSES, p)},
                'model': self.path.name, 'model_sha256': self.sha256[:12]}
