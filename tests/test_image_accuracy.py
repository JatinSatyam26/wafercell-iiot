# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The real-image accuracy report (docs/REAL_IMAGE_ACCURACY.md) recomputed from the committed bench-3 frames."""
import json

import pytest

pytest.importorskip('cv2')

from tools import image_accuracy as ia                    # noqa: E402

# Pixel counts are allowed 1 % (and tape brightness 1 level) between machines, in case another build decodes a
# JPEG slightly differently. Verdicts, scores and every count of wafers must match exactly.
PIXELS = ('blue_px', 'green_px', 'blue_wafers_min_px', 'green_wafers_max_px')


def close(a, b, key=''):
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(close(a[k], b[k], k) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(close(x, y, key) for x, y in zip(a, b))
    if key in PIXELS:
        return abs(a - b) <= max(2, 0.01 * max(a, b))
    if key == 'tape_v' and a is not None and b is not None:
        return abs(a - b) <= 1
    return a == b


@pytest.fixture(scope='module')
def result():
    recs = ia.measure(ia.load())
    return recs, ia.summary(recs)


def test_every_frame_is_the_one_the_edge_hashed_and_labelled(result):
    recs, s = result
    assert s['images'] == 20 and s['files_match_edge_hash'] == 20
    assert (s['blue_wafers'], s['green_wafers']) == (11, 9)
    assert {r['truth'] for r in recs} == {'blue', 'green'}
    # one blue and one green wafer per two-wafer cycle
    by_cycle = {}
    for r in recs:
        by_cycle.setdefault(r['cycle_id'], set()).add(r['truth'])
    assert all(v == {'blue', 'green'} for c, v in by_cycle.items() if sum(r['cycle_id'] == c for r in recs) == 2)


def test_scores_against_the_truth(result):
    _, s = result
    assert s['ai_label']['correct'] == 20 and s['ai_label']['ci95'] == (0.832, 1.0)
    assert s['hsv_live']['correct'] == 17
    # every live miss was a blue wafer called NO TAPE (fault 4); nothing was ever sorted to the wrong rack
    assert s['hsv_live']['confusion']['blue'] == {'blue': 8, 'green': 0, 'none': 3}
    assert s['hsv_live']['confusion']['green'] == {'blue': 0, 'green': 9, 'none': 0}


def test_offline_hsv_reproduces_the_live_check(result):
    recs, s = result
    assert s['hsv_offline_equals_live'] == 19
    odd = [r for r in recs if r['hsv_offline'] != r['hsv_live']]
    assert [(r['image'], r['hsv_live'], r['hsv_offline']) for r in odd] == [('c0011-w1', 'blue', 'none')]
    assert ia.MIN_PIXELS - 500 < odd[0]['blue_px'] < ia.MIN_PIXELS        # a borderline frame, not a different rule


def test_the_misses_are_the_darkest_blue_frames(result):
    recs, _ = result
    blue = {r['image']: r for r in recs if r['truth'] == 'blue'}
    missed = {k for k, r in blue.items() if r['hsv_live'] == 'none'}
    assert missed == {'c0008-w2', 'c0013-w1', 'c0017-w1'}
    assert max(blue[k]['tape_v'] for k in missed) <= 194
    assert set(sorted(blue, key=lambda k: blue[k]['tape_v'])[:3]) == missed
    assert all(blue[k]['blue_px'] < ia.MIN_PIXELS for k in missed)


def test_proposed_bound_on_these_frames(result):
    recs, s = result
    assert s['sweep'][200]['blue_wafers_below_min_pixels'] == 4
    assert close(s['sweep'][ia.PROPOSED_V], {'blue_wafers_min_px': 17069, 'green_wafers_max_px': 0,
                                             'blue_wafers_below_min_pixels': 0})
    assert s['sweep'][ia.PROPOSED_V]['blue_wafers_min_px'] > 4 * ia.MIN_PIXELS
    assert s['hsv_proposed']['correct'] == 20
    # below about V 100 the dark carrier starts to count as blue tape on green wafers
    assert s['sweep'][100]['green_wafers_max_px'] > 0


def test_committed_results_match(result):
    _, s = result
    saved = json.loads((ia.DAY / 'image_accuracy.json').read_text(encoding='utf-8'))
    fresh = json.loads(json.dumps(s))
    assert close({k: saved[k] for k in fresh}, fresh)
    assert saved['model_check'] == {'model_sha256': 'e9948b62fd4a', 'rerun_equals_live': 20,
                                    'label_unchanged_without_or_with_any_box': 20}
    assert saved['azure_copies_match_edge_hash'] == 20


def test_tolerance_is_narrow():
    assert close({'blue_px': 3813}, {'blue_px': 3850}) and not close({'blue_px': 3813}, {'blue_px': 3900})
    assert not close({'hsv_live': 'blue'}, {'hsv_live': 'none'})
    assert not close({'correct': 17}, {'correct': 16})


def test_clopper_pearson():
    assert ia.clopper_pearson(20, 20) == (0.832, 1.0)
    assert ia.clopper_pearson(17, 20) == (0.621, 0.968)
    assert ia.clopper_pearson(0, 10) == (0.0, 0.308)
