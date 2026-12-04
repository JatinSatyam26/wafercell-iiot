#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""Draw docs/architecture.png: the five IIoT layers of wafercell-iiot and the data flow (needs matplotlib)."""
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt                                    # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch     # noqa: E402

MAROON, GOLD, INK, GREY, LIGHT = '#8C1D40', '#FFC627', '#191919', '#5C6670', '#F4F5F7'
LAYERS = [   # (name, band colour, tag), bottom to top
    ('1  Physical device', '#EDE7E9', 'real cell'),
    ('2  Network /' + chr(10) + '    communication', '#F7F1DE', ''),
    ('3  Edge / gateway', '#E8EEF4', ''),
    ('4  Cloud / platform', '#E9F2EC', ''),
    ('5  Application', '#F1ECF4', ''),
]
W, H = 16.0, 9.0
X0, LABEL_W = 0.25, 2.55            # band start, layer-label column width
BAND_H, GAP, Y0 = 1.40, 0.24, 0.45


def band_y(i):
    return Y0 + i * (BAND_H + GAP)


def box(ax, x, y, w, h, title, lines=(), edge=GREY, face='white', title_color=INK, fs=10.5, lw=1.2):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle='round,pad=0.02,rounding_size=0.08',
                                linewidth=lw, edgecolor=edge, facecolor=face, zorder=3))
    ax.text(x + 0.12, y + h - 0.13, title, ha='left', va='top', fontsize=fs, fontweight='bold',
            color=title_color, zorder=4)
    for k, line in enumerate(lines):
        ax.text(x + 0.12, y + h - 0.45 - k * 0.25, line, ha='left', va='top', fontsize=8.6, color=INK, zorder=4)


def arrow(ax, x1, y1, x2, y2, label=None, color=MAROON, lw=2.2, label_dx=0.12, style='-|>', ls='-'):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle=style, mutation_scale=16, linewidth=lw,
                                 color=color, linestyle=ls, zorder=5))
    if label:
        ax.text((x1 + x2) / 2 + label_dx, (y1 + y2) / 2, label, fontsize=8.4, color=color, va='center',
                ha='left', fontweight='bold', zorder=6,
                bbox=dict(boxstyle='round,pad=0.15', facecolor='white', edgecolor='none', alpha=0.9))


def main():
    fig = plt.figure(figsize=(W, H), dpi=150)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, W)
    ax.set_ylim(0, H)
    ax.axis('off')
    fig.patch.set_facecolor('white')

    for i, (name, col, _) in enumerate(LAYERS):
        y = band_y(i)
        ax.add_patch(FancyBboxPatch((X0, y), W - 2 * X0, BAND_H, boxstyle='round,pad=0,rounding_size=0.10',
                                    linewidth=0, facecolor=col, zorder=1))
        ax.add_patch(FancyBboxPatch((X0, y), 0.09, BAND_H, boxstyle='square,pad=0', linewidth=0,
                                    facecolor=MAROON, zorder=2))
        ax.text(X0 + 0.25, y + BAND_H / 2, name, ha='left', va='center', fontsize=12, fontweight='bold',
                color=MAROON, zorder=4, wrap=True)

    cx = X0 + LABEL_W + 0.15          # first component column
    # ---- 1 physical
    y = band_y(0) + 0.14
    hb = BAND_H - 0.28
    box(ax, cx, y, 5.0, hb, 'Wafer-handling cell, bench 3 (real)',
        ['Micro850 PLC: sequencer, 15 fault codes', 'Dobot M1 Pro, myCobot Pro 600, conveyor, racks',
         'camera + Vision AI (tape colour pass / reject)'], edge=MAROON)
    box(ax, cx + 5.25, y, 3.35, hb, 'Simulator (demo)',
        ['plc_sim.py: bench 3 PLC program', 'bridges in --sim: no robots move', '127.0.0.1:5020 only'])
    box(ax, cx + 8.85, y, 3.9, hb, 'Data generated',
        ['12 holding registers, 17 coils', 'step, robot cmd/status, sensors,', 'vision verdict, fault code, counts'])

    # ---- 2 network
    y = band_y(1) + 0.14
    box(ax, cx, y, 5.0, hb, 'South: Modbus TCP (cell LAN)',
        ['READ ONLY: FC01 coils + FC03 registers', 'every 100 ms, 192.168.10.0/24', 'no write function code is ever sent'],
        edge=MAROON)
    box(ax, cx + 5.25, y, 7.5, hb, 'North: MQTT 3.1.1 over TLS 1.2 (port 8883), QoS 1',
        ['device identity edge01 / sim01, each with its own SAS key',
         'JSON event schema wafercell.event.v1, one message per event',
         'ISA-95 topic  asu/poly/rsil/wafercell/plc/events  (carried as property "uns")'], edge=MAROON)

    # ---- 3 edge
    y = band_y(2) + 0.14
    box(ax, cx, y, 12.75, hb, 'Edge gateway: laptop PC, edge_node.py (Python)',
        [], edge=MAROON)
    feats = [('Aggregation', '~290 values/s -> a few', 'events per wafer'),
             ('Local analytics', 'cycles, verdicts, deliveries,', 'faults, SEMI E10 state'),
             ('Buffering', 'SQLite outbox, seq per edge,', 'ack only on PUBACK'),
             ('Translation', 'Modbus registers ->', 'JSON over MQTT'),
             ('Security', 'read-only client, schema check,', 'TLS, device key, no inbound')]
    fw = 12.75 / len(feats)
    for k, (t, l1, l2) in enumerate(feats):
        fx = cx + 0.1 + k * fw
        ax.text(fx + 0.05, y + hb - 0.47, t, fontsize=9.4, fontweight='bold', color=MAROON, va='top', zorder=4)
        ax.text(fx + 0.05, y + hb - 0.74, l1, fontsize=8.4, color=INK, va='top', zorder=4)
        ax.text(fx + 0.05, y + hb - 0.97, l2, fontsize=8.4, color=INK, va='top', zorder=4)

    # ---- 4 cloud
    y = band_y(3) + 0.14
    box(ax, cx, y, 3.55, hb, 'Azure IoT Hub (F1)',
        ['device registry + per-device auth', 'built-in Event Hub endpoint', 'holds messages 1 day'], edge=MAROON)
    box(ax, cx + 3.8, y, 3.55, hb, 'cloud_ingest.py',
        ['receive-only key, consumer group', 'schema + device-id check', 'insert ON CONFLICT (edge_id, seq)'])
    box(ax, cx + 7.6, y, 5.15, hb, 'Neon PostgreSQL (cloud database)',
        ['cell.events: every event + raw register snapshot', 'views: cycles, wafers, faults, deliveries, images',
         'cell.kpi(): availability, MTTR, OEE; cell.fault_pareto()'], edge=MAROON)

    # ---- 5 application
    y = band_y(4) + 0.14
    box(ax, cx, y, 3.4, hb, 'Ignition Perspective HMI',
        ['operator screen at the bench', 'START / RESET buttons,', 'Vision AI camera panel'])
    box(ax, cx + 3.65, y, 4.6, hb, 'Grafana Cloud dashboard',
        ['KPI tiles, E10 + PLC-step timelines', 'cycle durations, faults by code', 'read-only login grafana_ro'], edge=MAROON)
    box(ax, cx + 8.5, y, 4.25, hb, 'AI assistant (MCP server)',
        ['"why did cycle 7 fault?" -> cited rows', '11 read-only tools, login mcp_ro', 'no tool can write or actuate'],
        edge=MAROON)

    # ---- data flow (up through the layers)
    top = lambda i: band_y(i) + BAND_H - 0.12        # noqa: E731
    bot = lambda i: band_y(i) + 0.16                  # noqa: E731
    arrow(ax, cx + 2.4, top(0), cx + 2.4, bot(1), 'PLC registers')
    arrow(ax, cx + 2.4, top(1), cx + 2.4, bot(2), 'read-only polls (Modbus TCP)')
    arrow(ax, cx + 1.8, top(2), cx + 1.8, bot(3), 'events: MQTT/TLS -> Azure (north link)')
    arrow(ax, cx + 3.55, band_y(3) + 0.7, cx + 3.8, band_y(3) + 0.7, None)
    arrow(ax, cx + 7.35, band_y(3) + 0.7, cx + 7.6, band_y(3) + 0.7, None)
    arrow(ax, cx + 9.4, top(3), cx + 7.0, bot(4), None, lw=1.8)
    arrow(ax, cx + 10.6, top(3), cx + 10.6, bot(4), 'SQL, read-only logins', lw=1.8)
    # the cell's own HMI talks to the PLC itself (not part of this pipeline): dashed, in the margin
    hx = cx - 0.09
    ax.plot([cx + 0.3, hx, hx, cx + 0.3], [bot(4) + 0.25, bot(4) + 0.25, top(0) - 0.25, top(0) - 0.25],
            color=GREY, lw=1.2, ls=(0, (4, 3)), zorder=2)

    ax.text(W / 2, H - 0.12, 'wafercell-iiot: five-layer IIoT architecture (bench 3)', ha='center', va='top',
            fontsize=15, fontweight='bold', color=INK)
    ax.text(W - X0, 0.22, 'Dashed: the cell\'s operator HMI talks to the PLC itself; this project never writes '
            'to the cell.\nPLC program and robot bridges: Alonso Preciado Martinez. Rest of the cell: Alonso Preciado Martinez and Jatin Satyam.',
            ha='right', va='center', fontsize=8.2, color=GREY)
    out = Path(__file__).resolve().parent / 'architecture.png'
    fig.savefig(out, dpi=150, facecolor='white')
    print(out)


if __name__ == '__main__':
    main()
