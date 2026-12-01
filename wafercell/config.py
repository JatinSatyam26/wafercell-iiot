# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""Settings shared by the edge, the ingestor and the tools: the .env file and the database URLs."""
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / '.env'
PREFIX = 'asu/poly/rsil/wafercell'          # ISA-95 topic root: enterprise/site/area/work centre


def load_env(path=ENV_PATH):
    """KEY=VALUE lines; an inline ' #' comment is dropped (a '#' inside a password is kept)."""
    env = {}
    if Path(path).exists():
        for line in Path(path).read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            env[k.strip()] = v.split(' #', 1)[0].strip().strip('"').strip("'")
    return env


def set_env(updates, path=ENV_PATH):
    """Write KEY=VALUE pairs into .env: replace existing lines, append new ones. Values are never printed."""
    p = Path(path)
    lines = p.read_text(encoding='utf-8').splitlines() if p.exists() else []
    done = set()
    for i, line in enumerate(lines):
        k = line.split('=', 1)[0].strip()
        if k in updates and not line.lstrip().startswith('#'):
            lines[i] = f'{k}={updates[k]}'
            done.add(k)
    for k, v in updates.items():
        if k not in done:
            lines.append(f'{k}={v}')
    p.write_text('\n'.join(lines) + '\n', encoding='utf-8')


DB_KEYS = {'neon': 'NEON_OWNER_URL', 'neon-ingest': 'NEON_INGEST_URL',
           'neon-grafana': 'NEON_GRAFANA_URL', 'neon-mcp': 'NEON_MCP_URL'}


def db_url(which, env=None):
    """'local' = the laptop's PostgreSQL (database wafercell_edge, role from setup_local_db.ps1);
    'neon', 'neon-ingest', 'neon-grafana', 'neon-mcp' = the cloud database as that role;
    anything containing '://' is used as given."""
    env = env if env is not None else load_env()
    if '://' in which:
        return which
    if which == 'local':
        user, pw = env.get('PG_EDGE_USER'), env.get('PG_EDGE_PASSWORD')
        if not (user and pw):
            raise SystemExit('PG_EDGE_USER / PG_EDGE_PASSWORD missing in .env (run setup_local_db.ps1)')
        host, port = env.get('PG_LOCAL_HOST') or '127.0.0.1', env.get('PG_LOCAL_PORT') or '5432'
        return f'postgresql://{quote(user)}:{quote(pw, safe="")}@{host}:{port}/{env.get("PG_EDGE_DB") or "wafercell_edge"}'
    key = DB_KEYS.get(which)
    if not key:
        raise SystemExit(f'unknown database {which!r}: use local, {", ".join(DB_KEYS)} or a postgresql:// URL')
    url = env.get(key, '')
    if not url or 'xxxx' in url or '...' in url:
        raise SystemExit(f'{key} is not set in .env yet')
    return url
