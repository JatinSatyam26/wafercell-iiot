# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The AI assistant's free-form query tool refuses anything but one SELECT, before it reaches a database."""
import json

import pytest

pytest.importorskip('mcp')


@pytest.fixture
def server(monkeypatch):
    import assistant.mcp_server as m
    calls = []
    monkeypatch.setattr(m, 'query', lambda sql, params=(): calls.append(sql) or [{'ok': True}])
    return m, calls


@pytest.mark.parametrize('sql', [
    'DELETE FROM cell.events',
    'UPDATE cell.events SET kind = 1',
    'DROP TABLE cell.events',
    'SELECT 1; DELETE FROM cell.events',
    'COPY cell.events TO STDOUT',
])
def test_run_select_refuses_anything_but_one_select(server, sql):
    m, calls = server
    assert 'error' in m.run_select(sql)[0]
    assert calls == []                          # nothing was sent to the database


def test_run_select_passes_a_select(server):
    m, calls = server
    assert m.run_select('SELECT count(*) FROM cell.events') == [{'ok': True}]
    assert calls == ['SELECT count(*) FROM cell.events']


def test_every_tool_is_declared_read_only(server):
    import asyncio
    m, _ = server
    tools = asyncio.run(m.mcp.list_tools())
    assert len(tools) >= 7
    for t in tools:
        assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is False


def test_show_wafer_image_verifies_the_hash(monkeypatch):
    import hashlib
    import io
    import assistant.mcp_server as m
    jpg = b'\xff\xd8 a wafer'
    row = {'cycle_id': 'r-c0001', 'disk': 1, 'captured_ts': 't', 'plc_verdict': 'pass (blue)', 'ai_label': 'blue',
           'ai_confidence': 0.9, 'agree': True, 'needs_review': False, 'blob': 'edge01/r/c0001-w1.jpg',
           'sha256': hashlib.sha256(jpg).hexdigest()}
    monkeypatch.setattr(m, 'query', lambda sql, params=(): [dict(row)])
    monkeypatch.setattr(m, 'load_env', lambda: {'AZURE_IMG_BASE': 'https://acct/c', 'AZURE_IMG_READ_SAS': 'sp=r&sig=x'})
    served = {'body': jpg}

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    urls = []
    monkeypatch.setattr('urllib.request.urlopen', lambda url, timeout=None: urls.append(url) or R(served['body']))
    out = m.show_wafer_image('r-c0001', 1)
    assert json.loads(out[0])['verified'] is True and len(out) == 2
    assert urls == ['https://acct/c/edge01/r/c0001-w1.jpg?sp=r&sig=x']
    served['body'] = b'\xff\xd8 another picture'                 # a changed blob is reported, not hidden
    assert json.loads(m.show_wafer_image('r-c0001', 1)[0])['verified'] is False


def test_show_wafer_image_without_an_upload_says_so(monkeypatch):
    import assistant.mcp_server as m
    monkeypatch.setattr(m, 'query', lambda sql, params=(): [])
    assert 'error' in json.loads(m.show_wafer_image('r-c0009', 1)[0])
