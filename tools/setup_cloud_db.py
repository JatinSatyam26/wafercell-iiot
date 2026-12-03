#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Create (or update) the cloud database: tables, views and the KPI function from
sql/cloud_schema.sql, and with --roles the three least-privilege logins.

    python tools/setup_cloud_db.py --db local            # test copy on the laptop's PostgreSQL
    python tools/setup_cloud_db.py --db neon --roles     # Neon, as neondb_owner from .env

--roles creates (or re-keys) on Neon:
    ingest_rw    INSERT/SELECT on the tables         -> NEON_INGEST_URL   (cloud_ingest.py)
    grafana_ro   SELECT only, read-only transactions -> NEON_GRAFANA_URL  (Grafana Cloud, Perspective)
    mcp_ro       SELECT only, read-only transactions -> NEON_MCP_URL      (the AI assistant's server)
Passwords are generated here and written straight into .env; nothing secret is printed.
"""
import argparse
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402

from wafercell.config import db_url, load_env, set_env  # noqa: E402

ROLES = {
    'ingest_rw': ('NEON_INGEST_URL', 'write'),
    'grafana_ro': ('NEON_GRAFANA_URL', 'read'),
    'mcp_ro': ('NEON_MCP_URL', 'read'),
}


def with_user(url, user, password):
    u = urlsplit(url)
    host = u.hostname + (f':{u.port}' if u.port else '')
    return urlunsplit((u.scheme, f'{user}:{password}@{host}', u.path, u.query, u.fragment))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--db', default='neon', help='local | neon | a postgresql:// URL')
    ap.add_argument('--roles', action='store_true', help='create/re-key the three logins and write their URLs to .env')
    a = ap.parse_args()

    env = load_env()
    url = db_url(a.db, env)
    ddl = (ROOT / 'sql' / 'cloud_schema.sql').read_text(encoding='utf-8')
    with psycopg.connect(url, autocommit=True, connect_timeout=15) as conn:
        server = conn.execute('SELECT current_database(), current_user, version()').fetchone()
        print(f'connected: database {server[0]} as {server[1]}; {server[2].split(",")[0]}')
        conn.execute(ddl)
        print('schema cell: tables, views, cell.kpi() and cell.fault_pareto() created/updated')
        for role, (_key, mode) in ROLES.items():         # functions are recreated: re-grant to existing readers
            if mode == 'read' and conn.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (role,)).fetchone():
                r = sql.Identifier(role)
                conn.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA cell TO {}').format(r))
                conn.execute(sql.SQL('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA cell TO {}').format(r))
        if a.roles:
            updates = {}
            for role, (key, mode) in ROLES.items():
                pw = secrets.token_urlsafe(24)
                exists = conn.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (role,)).fetchone()
                verb = 'ALTER' if exists else 'CREATE'
                conn.execute(sql.SQL('{} ROLE {} WITH LOGIN PASSWORD {}').format(
                    sql.SQL(verb), sql.Identifier(role), sql.Literal(pw)))
                r = sql.Identifier(role)
                conn.execute(sql.SQL('GRANT USAGE ON SCHEMA cell TO {}').format(r))
                if mode == 'write':
                    conn.execute(sql.SQL('GRANT SELECT, INSERT ON cell.events, cell.ingest_rejects TO {}').format(r))
                    conn.execute(sql.SQL('GRANT SELECT, INSERT, UPDATE ON cell.edge_status TO {}').format(r))
                    conn.execute(sql.SQL('GRANT USAGE ON ALL SEQUENCES IN SCHEMA cell TO {}').format(r))
                else:
                    conn.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA cell TO {}').format(r))
                    conn.execute(sql.SQL('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA cell TO {}').format(r))
                    conn.execute(sql.SQL('ALTER DEFAULT PRIVILEGES IN SCHEMA cell GRANT SELECT ON TABLES TO {}')
                                 .format(r))
                    conn.execute(sql.SQL('ALTER ROLE {} SET default_transaction_read_only = on').format(r))
                conn.execute(sql.SQL('ALTER ROLE {} SET search_path = cell, public').format(r))
                updates[key] = with_user(url, role, pw)
                print(f'role {role}: {verb.lower()}d ({mode}); URL written to .env as {key}')
            set_env(updates)
    print('done')


if __name__ == '__main__':
    main()
