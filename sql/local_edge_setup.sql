-- Local PostgreSQL setup for the edge measurement store (run by setup_local_db.ps1).
-- Creates: role ignition_edge (login), database wafercell_edge owned by it, table edge_events.
-- Safe to re-run: existing objects are kept, the role password is reset to the one in .env.
\set ON_ERROR_STOP on

SELECT 'CREATE ROLE ignition_edge LOGIN'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ignition_edge') \gexec
ALTER ROLE ignition_edge WITH LOGIN PASSWORD :'edge_pw';

SELECT 'CREATE DATABASE wafercell_edge OWNER ignition_edge'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'wafercell_edge') \gexec

\connect wafercell_edge
SET ROLE ignition_edge;

-- One row per Ignition tag value change, written by the tag Value Changed script.
-- ts_ignition is Ignition's own sample timestamp; this table + fake_plc.py's truth.jsonl
-- is the term paper's polling-error instrument.
CREATE TABLE IF NOT EXISTS edge_events (
    id             bigserial PRIMARY KEY,
    run_id         text,
    tag_path       text        NOT NULL,
    value_num      double precision,
    value_text     text,
    quality        text,
    ts_ignition    timestamptz NOT NULL,
    ts_script      timestamptz NOT NULL DEFAULT clock_timestamp(),
    poll_ms        integer,
    initial_change boolean,
    missed_events  boolean
);
CREATE INDEX IF NOT EXISTS edge_events_run_tag_ts ON edge_events (run_id, tag_path, ts_ignition);

SELECT current_database() AS database, current_user AS owner,
       (SELECT count(*) FROM edge_events) AS edge_events_rows;
