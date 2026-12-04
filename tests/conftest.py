# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""Shared test helpers. Tests never touch the real cell, Azure or Neon.

SQL tests run only when TEST_DATABASE_URL points at a throwaway PostgreSQL (CI starts one; locally, any
empty database you can drop). They create and drop their own schema `cell` there.
"""
import gzip
import json
import os
import sys
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURES = Path(__file__).resolve().parent / 'fixtures'


@pytest.fixture(scope='session')
def validator():
    schema = json.loads((ROOT / 'schemas' / 'wafercell.event.v1.json').read_text(encoding='utf-8'))
    return jsonschema.Draft202012Validator(schema)


@pytest.fixture(scope='session')
def bench3_polls():
    """Real raw polls from bench 3, 2026-12-01 22:22:30-22:43:00 UTC (edge --raw-log): the end of a faulted
    cycle, two complete cycles and three fault-3 cycles."""
    with gzip.open(FIXTURES / 'bench3_2026-12-01_2222-2243_raw.jsonl.gz', 'rt', encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]


@pytest.fixture(scope='session')
def bench3_dec3_polls():
    """Every poll in which a value changed, bench 3, 2026-12-03 20:48-00:29 UTC (edge --raw-log): 20 cycles,
    including three wafers the Pro 600 dropped back into the carrier while the PLC counted them as sorted
    (c0011 wafer 2, c0012 wafer 2, c0016 wafer 2; seen by the operator, runs/bench3/2026-12-03/operator_notes.md)."""
    with gzip.open(FIXTURES / 'bench3_2026-12-03_raw.jsonl.gz', 'rt', encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]


@pytest.fixture(scope='session')
def bench3_events():
    """The published bench-3 events of 2026-11-30 and 2026-12-01 (data/bench3), in seq order (1-180)."""
    out = []
    for day in ('2026-11-30', '2026-12-01'):
        out += [json.loads(line) for line in
                (ROOT / 'data' / 'bench3' / day / 'events.jsonl').read_text(encoding='utf-8').splitlines() if line]
    return out


@pytest.fixture(scope='session')
def bench3_dec3_events():
    """The published events of 2026-12-03 (data/bench3/2026-12-03/events.jsonl), as the edge sent them, in seq order."""
    return [json.loads(line) for line in
            (ROOT / 'data' / 'bench3' / '2026-12-03' / 'events.jsonl').read_text(encoding='utf-8').splitlines() if line]


def replay(polls, run_id='test-run', edge_id='edge01'):
    from wafercell.derive import Deriver
    d = Deriver(edge_id, run_id, 'modbus_poll', 100.0)
    events = []
    for r in polls:
        events += d.update(r['t_recv'], r['hr'], r['co'])
    return events


@pytest.fixture
def pg():
    """A connection to the throwaway test database with sql/cloud_schema.sql applied; schema dropped after."""
    url = os.environ.get('TEST_DATABASE_URL')
    if not url:
        pytest.skip('TEST_DATABASE_URL not set (SQL tests need a throwaway PostgreSQL)')
    psycopg = pytest.importorskip('psycopg')
    conn = psycopg.connect(url, autocommit=True)
    conn.execute('DROP SCHEMA IF EXISTS cell CASCADE')
    conn.execute((ROOT / 'sql' / 'cloud_schema.sql').read_text(encoding='utf-8'))
    yield conn
    conn.execute('DROP SCHEMA IF EXISTS cell CASCADE')
    conn.close()
