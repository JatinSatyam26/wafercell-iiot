#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Read-only poller + scorer: polls a Modbus server (the fake PLC or the real
Micro850) at a fixed period, records every sample, then scores what it saw
against fake_plc.py's ground-truth log.

    python capture_check.py --port 5020 --poll-ms 250 --truth ../runs/<run-id>/truth.jsonl

It only ever issues FC03 Read Holding Registers and FC01 Read Coils; the client
object is wrapped so no write method is reachable.

Scoring, per register state in the truth log (a value v held from t_i until
the next change t_next):
  captured     some sample read v with t_recv in [t_i, t_next + rtt_slack]
  error_ms     (first such t_recv) - t_i
States shorter than the polling period are the ones expected to be missed;
the short 'done' (status 2) dwell is the first casualty.
"""
import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wafercell.cellmap import COIL_BY_ADDR, COIL_READ_COUNT, HR_BY_ADDR, HR_READ_COUNT  # noqa: E402

WATCH_HR = {a: n for a, n in HR_BY_ADDR.items() if a < HR_READ_COUNT}   # every named register in the one FC03 read (heartbeat at 60 is outside it)
WATCH_CO = COIL_BY_ADDR     # every named coil


class ReadOnlyModbus:
    """Exposes reads only. There is deliberately no write method on this class."""

    def __init__(self, host, port, timeout):
        self._c = ModbusTcpClient(host, port=port, timeout=timeout, retries=0)

    def connect(self):
        return self._c.connect()

    def read_holding_registers(self, address, count):
        return self._c.read_holding_registers(address, count=count)

    def read_coils(self, address, count):
        return self._c.read_coils(address, count=count)

    def close(self):
        self._c.close()


def load_truth(path):
    recs = [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
    return recs


def poll(args):
    cli = ReadOnlyModbus(args.host, args.port, args.timeout)
    if not cli.connect():
        sys.exit(f'cannot connect to {args.host}:{args.port}')
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    samples, errors = [], 0
    period = args.poll_ms / 1000.0
    t_end = time.monotonic() + args.duration if args.duration else None
    next_t = time.monotonic()
    print(f'polling {args.host}:{args.port} every {args.poll_ms} ms (FC03 + FC01 only) -> {out}', flush=True)
    with open(out, 'w', encoding='utf-8', buffering=1) as f:
        try:
            while True:
                if t_end and time.monotonic() >= t_end:
                    break
                if args.truth and Path(args.truth).exists() and samples and len(samples) % 20 == 0:
                    tail = Path(args.truth).read_text(encoding='utf-8').rstrip().rsplit('\n', 1)[-1]
                    if '"kind":"run_end"' in tail or '"kind":"all_cycles_done"' in tail:
                        break
                t_send = time.time_ns()
                try:
                    rh = cli.read_holding_registers(0, HR_READ_COUNT)
                    rc = cli.read_coils(0, COIL_READ_COUNT)
                except (OSError, ModbusException) as e:
                    if samples:                         # server went away after a run: end of capture
                        print(f'server closed the connection ({type(e).__name__}); stopping', flush=True)
                        break
                    raise
                t_recv = time.time_ns()
                if rh.isError() or rc.isError():
                    errors += 1
                else:
                    s = {'t_send': t_send, 't_recv': t_recv,
                         'hr': {a: rh.registers[a] for a in WATCH_HR},
                         'co': {a: int(rc.bits[a]) for a in WATCH_CO}}
                    samples.append(s)
                    f.write(json.dumps(s, separators=(',', ':')) + '\n')
                next_t += period
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_t = time.monotonic()           # fell behind; do not burst to catch up
        except KeyboardInterrupt:
            pass
    cli.close()
    print(f'{len(samples)} samples, {errors} errored polls', flush=True)
    return samples


def score(truth, samples, rtt_slack_ms):
    by_reg = defaultdict(list)                          # (table, addr) -> [(t_ns, new_value, old_value)]
    for r in truth:
        if r['kind'] in ('reg', 'coil'):
            if (r['table'] == 'hr' and r['addr'] in WATCH_HR) or (r['table'] == 'co' and r['addr'] in WATCH_CO):
                by_reg[(r['table'], r['addr'])].append((r['t_ns'], r['new'], r['old']))
    if not samples:
        return {}
    first_sample, last_sample = samples[0]['t_recv'], samples[-1]['t_recv']
    slack = rtt_slack_ms * 1e6
    results = defaultdict(lambda: {'n': 0, 'captured': 0, 'errors_ms': [], 'dwells_ms': []})
    for (table, addr), changes in by_reg.items():
        name = (WATCH_HR if table == 'hr' else WATCH_CO)[addr]
        for i, (t_i, v, old) in enumerate(changes):
            t_next = changes[i + 1][0] if i + 1 < len(changes) else None
            if t_i < first_sample or (t_next or t_i) > last_sample:
                continue                                 # outside the polled window: not scorable
            key = f'{name} {old}->{v}'
            res = results[key]
            res['n'] += 1
            if t_next:
                res['dwells_ms'].append((t_next - t_i) / 1e6)
            hi = (t_next + slack) if t_next else float('inf')
            hit = next((s['t_recv'] for s in samples
                        if t_i <= s['t_recv'] <= hi and s[table][addr] == v), None)
            if hit is not None:
                res['captured'] += 1
                res['errors_ms'].append((hit - t_i) / 1e6)
    return results


def report(results, truth, samples, poll_ms):
    writes = [r for r in truth if r['kind'] == 'write_attempt']
    print(f'\n=== capture vs ground truth at {poll_ms} ms polling ===')
    print(f'{"transition":24s} {"n":>5s} {"captured":>9s} {"rate":>7s} {"med err":>9s} {"p95 err":>9s} {"min dwell":>10s}')
    tot_n = tot_c = 0
    for key in sorted(results):
        r = results[key]
        tot_n += r['n']
        tot_c += r['captured']
        e = sorted(r['errors_ms'])
        med = f'{statistics.median(e):.1f}' if e else '-'
        p95 = f'{e[min(len(e) - 1, int(0.95 * len(e)))]:.1f}' if e else '-'
        dw = f'{min(r["dwells_ms"]):.0f}' if r['dwells_ms'] else '-'
        rate = r['captured'] / r['n'] if r['n'] else 0
        print(f'{key:24s} {r["n"]:5d} {r["captured"]:9d} {rate:7.1%} {med:>9s} {p95:>9s} {dw:>10s}')
    print(f'{"ALL":24s} {tot_n:5d} {tot_c:9d} {(tot_c / tot_n if tot_n else 0):7.1%}')
    rtts = [(s['t_recv'] - s['t_send']) / 1e6 for s in samples]
    if rtts:
        print(f'poll round trip: median {statistics.median(rtts):.2f} ms, max {max(rtts):.2f} ms')
    print(f'write attempts seen by the PLC: {len(writes)}')
    return tot_n, tot_c


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=5020)
    ap.add_argument('--poll-ms', type=float, default=250)
    ap.add_argument('--timeout', type=float, default=1.0)
    ap.add_argument('--duration', type=float, default=0, help='s to poll; 0 = until the truth log ends (needs --truth)')
    ap.add_argument('--truth', default=None, help="fake_plc.py's truth.jsonl, for scoring")
    ap.add_argument('--out', default=None, help='samples JSONL; default next to the truth log')
    ap.add_argument('--rtt-slack-ms', type=float, default=5.0)
    ap.add_argument('--score-only', action='store_true', help='score an existing --out file without polling')
    a = ap.parse_args()
    if not a.out:
        base = Path(a.truth).parent if a.truth else Path('.')
        a.out = str(base / f'observed_{int(a.poll_ms)}ms.jsonl')
    if a.score_only:
        samples = [json.loads(l) for l in Path(a.out).read_text(encoding='utf-8').splitlines() if l.strip()]
        for s in samples:
            s['hr'] = {int(k): v for k, v in s['hr'].items()}
            s['co'] = {int(k): v for k, v in s['co'].items()}
    else:
        if not a.duration and not a.truth:
            sys.exit('give --duration or --truth')
        samples = poll(a)
    if a.truth:
        truth = load_truth(a.truth)
        report(score(truth, samples, a.rtt_slack_ms), truth, samples, a.poll_ms)


if __name__ == '__main__':
    main()
