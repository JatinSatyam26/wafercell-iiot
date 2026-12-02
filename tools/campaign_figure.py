"""Fig. 3 and campaign numbers: four read-only pollers (100/250/500/1000 ms) against the stand-in PLC's
ground-truth log. Scoring follows tools/capture_check.py (a state is captured if some sample read its value
between its start and the next change + 5 ms slack; error = first such receive time - true time).
usage: python -I make_fig3.py <campaign_run_dir> <out_dir>   -> fig3_campaign.png, campaign_scores.json
"""
import bisect
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

RUN, OUT = Path(sys.argv[1]), Path(sys.argv[2])
PERIODS = (100, 250, 500, 1000)
SLACK = 5e6
BLUE, ORANGE, AQUA, PURPLE = '#2a78d6', '#eb6834', '#1baf7a', '#8a5cd1'
COL = dict(zip(PERIODS, (BLUE, AQUA, ORANGE, PURPLE)))
INK, SEC, MUTED, GRID, BASE = '#0b0b0b', '#52514e', '#898781', '#e1e0d9', '#c3c2b7'
plt.rcParams.update({'font.family': 'sans-serif', 'font.sans-serif': ['Segoe UI', 'Arial', 'DejaVu Sans'],
                     'font.size': 8, 'axes.edgecolor': BASE, 'axes.linewidth': 0.8, 'xtick.color': SEC,
                     'ytick.color': SEC, 'axes.labelcolor': INK, 'legend.frameon': False,
                     'axes.spines.top': False, 'axes.spines.right': False, 'savefig.dpi': 300})

truth = [json.loads(l) for l in (RUN / 'truth.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
watched = None
by = defaultdict(list)
for r in truth:
    if r['kind'] in ('reg', 'coil'):
        by[(r['table'], str(r['addr']), r['name'])].append((r['t_ns'], r['new'], r['old']))
writes = sum(1 for r in truth if r['kind'] == 'write_attempt')
cycles = sum(1 for r in truth if r['kind'] == 'cycle_end')
faults = sum(1 for r in truth if r['kind'] == 'fault')


def score(samples):
    t = [s['t_recv'] for s in samples]
    first, last = t[0], t[-1]
    out = []                      # (name, old, new, dwell_ms, captured, err_ms)
    for (tbl, addr, name), ch in by.items():
        if addr not in samples[0][tbl]:
            continue
        for i, (t_i, v, old) in enumerate(ch):
            t_next = ch[i + 1][0] if i + 1 < len(ch) else None
            if t_next is None or t_i < first or t_next > last:
                continue
            j = bisect.bisect_left(t, t_i)
            hit = None
            while j < len(t) and t[j] <= t_next + SLACK:
                if samples[j][tbl][addr] == v:
                    hit = t[j]; break
                j += 1
            out.append((name, old, v, (t_next - t_i) / 1e6, hit is not None, (hit - t_i) / 1e6 if hit else None))
    return out


res, rtt = {}, {}
for p in PERIODS:
    s = [json.loads(l) for l in (RUN / f'samples_{p}.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    res[p] = score(s)
    r = sorted((x['t_recv'] - x['t_send']) / 1e6 for x in s)
    rtt[p] = {'median': statistics.median(r), 'p95': r[int(0.95 * len(r))], 'n_polls': len(s)}


def q(xs, f):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(f * len(xs)))]


summary = {'cycles': cycles, 'faults': faults, 'write_attempts': writes, 'rtt': rtt, 'periods': {}}
for p in PERIODS:
    rows = res[p]
    done = [x for x in rows if x[0] in ('m1_status', 'p6_status') and x[2] == 2]
    err = [x[5] for x in rows if x[4]]
    pred_done = statistics.mean(min(1, x[3] / p) for x in done) if done else None
    long_ = [x for x in rows if x[3] >= p]
    short = [x for x in rows if x[3] < p]
    summary['periods'][p] = {
        'n': len(rows), 'captured': sum(x[4] for x in rows),
        'done_n': len(done), 'done_captured': sum(x[4] for x in done),
        'done_dwell_median_ms': statistics.median(x[3] for x in done) if done else None,
        'done_predicted': pred_done,
        'short_n': len(short), 'short_captured': sum(x[4] for x in short),
        'long_n': len(long_), 'long_captured': sum(x[4] for x in long_),
        'err_median_ms': statistics.median(err), 'err_p95_ms': q(err, 0.95), 'err_max_ms': max(err),
        'err_over_T_plus_rtt': sum(1 for e in err if e > p + 2 * rtt[p]['p95'] + 5),
    }
OUT.mkdir(parents=True, exist_ok=True)
(OUT / 'campaign_scores.json').write_text(json.dumps(summary, indent=1), encoding='utf-8')
print(json.dumps(summary, indent=1))

# ---- figure: (a) capture rate vs dwell bin with the min(1, d/T) prediction, (b) timestamp error vs period
BINS = [(0, 100), (100, 200), (200, 500), (500, 1000), (1000, 2000), (2000, 1e9)]
BLAB = ['<100', '100-200', '200-500', '0.5-1 s', '1-2 s', '>2 s']
fig, (a, b) = plt.subplots(1, 2, figsize=(6.5, 2.5), gridspec_kw={'width_ratios': [1.55, 1]})
xs = range(len(BINS))
for p in PERIODS:
    rate, pred, ns = [], [], []
    for lo, hi in BINS:
        xb = [x for x in res[p] if lo <= x[3] < hi]
        ns.append(len(xb))
        rate.append(sum(x[4] for x in xb) / len(xb) if xb else None)
        pred.append(statistics.mean(min(1, x[3] / p) for x in xb) if xb else None)
    a.plot(xs, rate, marker='o', ms=3.5, lw=1.5, color=COL[p], label=f'{p} ms')
    a.plot(xs, pred, lw=0.9, ls=(0, (3, 2)), color=COL[p], alpha=0.8)
a.set_xticks(list(xs)); a.set_xticklabels(BLAB, fontsize=6.8)
a.set_xlabel('true dwell of the state entered (ms)', fontsize=7.5)
a.set_ylabel('share of transitions captured', fontsize=7.5)
a.set_ylim(0, 1.05); a.grid(True, axis='y', color=GRID, lw=0.8); a.set_axisbelow(True); a.tick_params(length=0)
a.legend(title='polling period', fontsize=6.6, title_fontsize=6.6, loc='lower right')
a.set_title('(a) capture by dwell; solid measured, dashed min(1, d/T)', loc='left', fontsize=7, color=SEC)
med = [summary['periods'][p]['err_median_ms'] for p in PERIODS]
p95 = [summary['periods'][p]['err_p95_ms'] for p in PERIODS]
xp = range(len(PERIODS))
b.bar([x - 0.18 for x in xp], med, width=0.36, color=BLUE, label='median')
b.bar([x + 0.18 for x in xp], p95, width=0.36, color=ORANGE, label='95th percentile')
for x, p in zip(xp, PERIODS):
    b.plot([x - 0.42, x + 0.42], [p, p], color=INK, lw=1.0)
b.set_xticks(list(xp)); b.set_xticklabels([f'{p}' for p in PERIODS])
b.set_xlabel('polling period T (ms)', fontsize=7.5); b.set_ylabel('timestamp error (ms)', fontsize=7.5)
b.grid(True, axis='y', color=GRID, lw=0.8); b.set_axisbelow(True); b.tick_params(length=0)
b.legend(fontsize=6.6, loc='upper left')
b.set_ylim(0, max(PERIODS) * 1.12)
b.set_title('(b) timestamp error; black line = one period', loc='left', fontsize=7, color=SEC)
fig.tight_layout(pad=0.4)
fig.savefig(OUT / 'fig3_campaign.png'); plt.close(fig)
print('written', OUT / 'fig3_campaign.png')
