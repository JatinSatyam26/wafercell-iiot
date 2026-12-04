#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Accuracy of the two tape checks on the REAL wafer images from bench 3 (2026-12-03): the cell's HSV colour
check (which writes the PLC's verdict) and the Isaac-Sim-trained edge AI (which only records its answer).

    python tools/image_accuracy.py                                  # scores, HSV re-measurement, threshold sweep
    python tools/image_accuracy.py --model <tape_cls.onnx>          # + re-run the AI and the overlay test
    python tools/image_accuracy.py --azure                          # + check each Azure copy's hash (.env read SAS)
    python tools/image_accuracy.py --json data/bench3/2026-12-03/image_accuracy.json --figure docs/img/real_image_v_sweep.png

Inputs (all in data/bench3/2026-12-03/): images/ (the 20 frames the edge saved), vision_events.jsonl (the
'image' and 'inspection' events as stored in the cloud database, without the register snapshots) and image_truth.csv (what each
wafer really was: from the operator's report at the bench where there is one, otherwise from the photo).

The HSV rule below is a copy of the cell's vision_core.py (provided with the cell, not part of this repo),
so its thresholds can be measured offline. Two limits of that re-measurement: the live check votes over 5
raw camera frames, while the edge saved ONE frame as JPEG (quality 70) with the check's ROI box drawn on it.
"""
import argparse
import csv
import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DAY = ROOT / 'data' / 'bench3' / '2026-12-03'

# vision_core.py (the cell's colour check), copied unchanged
ROI = (220, 140, 200, 200)                       # x, y, w, h
BLUE = ((97, 120, 200), (125, 255, 255))         # pass
GREEN = ((78, 90, 120), (95, 255, 255))          # reject
MIN_PIXELS = 4000
NAMES = {1: 'blue', 2: 'green', 3: 'none'}       # PLC Vision_Result: 1 pass, 2 reject, 3 NO TAPE (fault 4)
SWEEP_V = (100, 120, 150, 160, 170, 180, 190, 200)
PROPOSED_V = 170


def load(day=DAY):
    truth = {r['image']: r for r in csv.DictReader(open(day / 'image_truth.csv', encoding='utf-8'))}
    ev = [json.loads(x) for x in open(day / 'vision_events.jsonl', encoding='utf-8') if x.strip()]
    recs = []
    for name, t in truth.items():
        img = next(e for e in ev if e['kind'] == 'image' and e['cycle_id'] == t['cycle_id'] and e['disk'] == int(t['disk']))
        ins = next(e for e in ev if e['kind'] == 'inspection' and e['cycle_id'] == t['cycle_id']
                   and e['disk'] == int(t['disk']))
        recs.append({'image': name, 'cycle_id': t['cycle_id'], 'disk': int(t['disk']), 'truth': t['truth'],
                     'truth_source': t['truth_source'], 'path': day / 'images' / f'{name}.jpg',
                     'sha256': img['data']['sha256'], 'blob': img['data']['blob'], 'ai': img['data']['model'],
                     'hsv_live': NAMES[ins['data']['result']]})
    return recs


def _mask(hsv, lo, hi):
    import cv2
    import numpy as np
    m = cv2.inRange(hsv, np.array(lo), np.array(hi))
    return cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))   # as in vision_core.mask_for


def roi_hsv(bgr):
    import cv2
    x, y, w, h = ROI
    return cv2.cvtColor(bgr[y:y + h, x:x + w], cv2.COLOR_BGR2HSV)


def hsv_classify(bgr, blue_v_min=BLUE[0][2]):
    """vision_core.classify() on one frame, with the blue range's lower V bound as a parameter."""
    import cv2
    hsv = roi_hsv(bgr)
    p = int(cv2.countNonZero(_mask(hsv, (BLUE[0][0], BLUE[0][1], blue_v_min), BLUE[1])))
    r = int(cv2.countNonZero(_mask(hsv, *GREEN)))
    if p < MIN_PIXELS and r < MIN_PIXELS:
        return 'none', p, r
    return ('blue' if p > r else 'green'), p, r


def blue_tape_v(bgr):
    """Median brightness (V) of the blue-hue, saturated pixels in the ROI, whatever their V."""
    import numpy as np
    hsv = roi_hsv(bgr)
    m = _mask(hsv, (BLUE[0][0], BLUE[0][1], 0), BLUE[1]) > 0
    return int(np.median(hsv[..., 2][m])) if m.any() else None


def clopper_pearson(k, n, conf=0.95):
    """Exact two-sided interval for k successes in n (bisection on the binomial tail, no scipy)."""
    a = (1 - conf) / 2

    def cdf(x, p):                                   # P(X <= x)
        return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(x + 1))

    def solve(f):
        lo, hi = 0.0, 1.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) else (lo, mid)
        return (lo + hi) / 2
    lower = 0.0 if k == 0 else solve(lambda p: 1 - cdf(k - 1, p) < a)
    upper = 1.0 if k == n else solve(lambda p: cdf(k, p) >= a)
    return round(lower, 3), round(upper, 3)


def confusion(recs, key):
    labels = ('blue', 'green', 'none')
    return {t: {p: sum(1 for r in recs if r['truth'] == t and r[key] == p) for p in labels} for t in ('blue', 'green')}


def measure(recs):
    import cv2
    import numpy as np
    for r in recs:
        b = r['path'].read_bytes()
        r['file_sha256_ok'] = hashlib.sha256(b).hexdigest() == r['sha256']
        img = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
        r['ai_label'] = r['ai']['label']
        r['hsv_offline'], r['blue_px'], r['green_px'] = hsv_classify(img)
        r['tape_v'] = blue_tape_v(img) if r['truth'] == 'blue' else None
        r['sweep'] = {v: hsv_classify(img, v)[1] for v in SWEEP_V}
        r['hsv_proposed'] = hsv_classify(img, PROPOSED_V)[0]
    return recs


def summary(recs):
    n = len(recs)
    out = {'images': n, 'truth_from_operator': sum(r['truth_source'] == 'operator' for r in recs),
           'files_match_edge_hash': sum(r['file_sha256_ok'] for r in recs)}
    for key in ('ai_label', 'hsv_live', 'hsv_offline', 'hsv_proposed'):
        k = sum(r[key] == r['truth'] for r in recs)
        out[key] = {'correct': k, 'of': n, 'ci95': clopper_pearson(k, n), 'confusion': confusion(recs, key)}
    out['hsv_offline_equals_live'] = sum(r['hsv_offline'] == r['hsv_live'] for r in recs)
    out['ai_confidence'] = [min(r['ai']['confidence'] for r in recs), max(r['ai']['confidence'] for r in recs)]
    blue = [r for r in recs if r['truth'] == 'blue']
    green = [r for r in recs if r['truth'] == 'green']
    out['blue_wafers'], out['green_wafers'] = len(blue), len(green)
    out['sweep'] = {v: {'blue_wafers_min_px': min(r['sweep'][v] for r in blue),
                        'green_wafers_max_px': max(r['sweep'][v] for r in green),
                        'blue_wafers_below_min_pixels': sum(r['sweep'][v] < MIN_PIXELS for r in blue)}
                    for v in SWEEP_V}
    out['per_image'] = [{k: r[k] for k in ('image', 'truth', 'truth_source', 'hsv_live', 'hsv_offline', 'ai_label',
                                           'blue_px', 'green_px', 'tape_v', 'hsv_proposed')}
                        | {'ai_confidence': r['ai']['confidence']} for r in recs]
    return out


def rerun_model(recs, model_path):
    """The AI again on the saved files (must equal what the edge recorded live), then with the ROI box
    removed (inpainted) and redrawn in each verdict colour: the answer must not follow the box."""
    import cv2
    import numpy as np
    from wafercell.tape_model import TapeModel
    m = TapeModel(model_path)
    x, y, w, h = ROI
    same = box_ok = 0
    for r in recs:
        img = cv2.imread(str(r['path']))
        same += m.classify(img)['probs'] == r['ai']['probs']
        mask = np.zeros(img.shape[:2], np.uint8)
        cv2.rectangle(mask, (x, y), (x + w, y + h), 255, 11)
        mask[max(0, y - 30):y + 4, x - 4:x + 210] = 255          # the box's caption
        clean = cv2.inpaint(img, mask, 5, cv2.INPAINT_TELEA)
        labels = {m.classify(clean)['label']}
        for col in ((0, 0, 255), (255, 0, 0), (0, 200, 0), (255, 255, 255)):
            b = clean.copy()
            cv2.rectangle(b, (x, y), (x + w, y + h), col, 2)
            labels.add(m.classify(b)['label'])
        box_ok += labels == {r['ai']['label']}
    return {'model_sha256': m.sha256[:12], 'rerun_equals_live': same, 'label_unchanged_without_or_with_any_box': box_ok}


def check_azure(recs):
    import urllib.request
    from edge.edge_node import load_env
    env = load_env(ROOT / '.env')
    base, sas = env['AZURE_IMG_BASE'], env['AZURE_IMG_READ_SAS']
    ok = 0
    for r in recs:
        with urllib.request.urlopen(f"{base}/{r['blob']}?{sas.lstrip('?')}", timeout=20) as u:
            ok += hashlib.sha256(u.read()).hexdigest() == r['sha256']
    return ok


def figure(recs, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    ink, ink2, grid = '#191919', '#666666', '#e5e5e5'
    miss_c, pass_c = '#f47230', '#257de0'
    fig, ax = plt.subplots(figsize=(8, 4.6), dpi=150)
    vs = sorted(SWEEP_V)
    for r in [r for r in recs if r['truth'] == 'blue']:
        missed = r['hsv_live'] != 'blue'
        ax.plot(vs, [r['sweep'][v] for v in vs], color=miss_c if missed else pass_c, lw=2, alpha=0.95,
                marker='o', ms=4, zorder=3 if missed else 2,
                label=('missed live (NO TAPE)' if missed else 'passed live'))
    ax.axhline(MIN_PIXELS, color=ink2, lw=1, ls='--')
    ax.text(166, MIN_PIXELS + 350, f'MIN_PIXELS = {MIN_PIXELS}: fewer blue pixels than this = NO TAPE', color=ink2,
            fontsize=8)
    for v, txt in ((200, 'current V >= 200'), (PROPOSED_V, f'proposed V >= {PROPOSED_V}')):
        ax.axvline(v, color=ink2, lw=1, ls=':')
        ax.text(v - 1, 20500, txt, color=ink, fontsize=8, ha='left')
    h, l = ax.get_legend_handles_labels()
    keep = dict(zip(l, h))
    ax.legend(keep.values(), keep.keys(), frameon=False, fontsize=8, loc='lower right', labelcolor=ink)
    ax.set_xlabel("lower brightness bound (V) of the blue range", color=ink, fontsize=9)
    ax.set_ylabel('blue pixels in the ROI', color=ink, fontsize=9)
    n_blue = sum(r['truth'] == 'blue' for r in recs)
    ax.set_title(f'Blue wafers, bench 3, 2026-12-03 ({n_blue} real frames): blue pixels counted by the cell\'s HSV '
                 'check\nas its brightness bound is lowered', color=ink, fontsize=10, loc='left')
    ax.set_ylim(0, 21500)
    ax.set_xlim(205, 95)                             # read left to right: the bound being lowered
    ax.grid(axis='y', color=grid, lw=0.8)
    for s in ('top', 'right'):
        ax.spines[s].set_visible(False)
    for s in ('left', 'bottom'):
        ax.spines[s].set_color(grid)
    ax.tick_params(colors=ink2, labelsize=8)
    fig.tight_layout()
    fig.savefig(path)


def markdown(s):
    rows = ['| Image | Truth (source) | HSV live | HSV offline | AI (confidence) | Blue px (V>=200) | Tape median V |'
            ' HSV with V>=170 |', '|---|---|---|---|---|---|---|---|']
    for r in s['per_image']:
        rows.append(f"| {r['image']} | {r['truth']} ({r['truth_source']}) | {r['hsv_live']} | {r['hsv_offline']} | "
                    f"{r['ai_label']} ({r['ai_confidence']:.2f}) | {r['blue_px']} | {r['tape_v'] or ''} | "
                    f"{r['hsv_proposed']} |")
    rows += ['', '| Blue lower V | Fewest blue px on a blue wafer | Blue wafers below 4000 | Most blue px on a green wafer |',
             '|---|---|---|---|']
    for v, x in sorted(s['sweep'].items(), reverse=True):
        rows.append(f"| {v} | {x['blue_wafers_min_px']} | {x['blue_wafers_below_min_pixels']} of {s['blue_wafers']} | "
                    f"{x['green_wafers_max_px']} |")
    return '\n'.join(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--model', help='tape_cls.onnx: re-run the AI on the saved files and test the overlay box')
    ap.add_argument('--azure', action='store_true', help="download each image's Azure copy and check its hash")
    ap.add_argument('--json', help='write the results here')
    ap.add_argument('--figure', help='write the threshold-sweep figure here (needs matplotlib)')
    a = ap.parse_args()

    recs = measure(load())
    s = summary(recs)
    if a.model:
        s['model_check'] = rerun_model(recs, a.model)
    if a.azure:
        s['azure_copies_match_edge_hash'] = check_azure(recs)
    print(markdown(s))
    for k in ('ai_label', 'hsv_live', 'hsv_offline', 'hsv_proposed'):
        print(f"{k:13s} {s[k]['correct']}/{s[k]['of']}  95% CI {s[k]['ci95']}")
    print({k: s[k] for k in ('files_match_edge_hash', 'hsv_offline_equals_live', 'ai_confidence', 'truth_from_operator')
           + (('model_check',) if a.model else ()) + (('azure_copies_match_edge_hash',) if a.azure else ())})
    if a.json:
        Path(a.json).write_text(json.dumps(s, indent=1) + '\n', encoding='utf-8')
    if a.figure:
        figure(recs, a.figure)


if __name__ == '__main__':
    main()
