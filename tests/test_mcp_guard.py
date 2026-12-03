# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""The AI assistant's free-form query tool refuses anything but one SELECT, before it reaches a database."""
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
