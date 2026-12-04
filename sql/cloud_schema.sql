-- Copyright (c) 2026 Jatin Satyam
-- SPDX-License-Identifier: Apache-2.0
--
-- Cloud database for the wafer cell (Neon PostgreSQL; the same file runs on a local PostgreSQL for tests).
-- Safe to re-run: tables are created only if missing, views and functions are replaced.
--
-- One table holds the truth: cell.events, one row per edge event, unique on (edge_id, seq), so a
-- message delivered twice (MQTT QoS 1 is at-least-once) is stored once. Everything else is a view.
--
--   cell.cycles          one row per START (two wafers): start, end, duration, result, pass/reject
--   cell.wafers          one row per wafer: yellow level, the camera's verdict
--   cell.faults          one row per fault: code, text, station, step, time to clear
--   cell.e10_intervals   SEMI E10-style state intervals (PRODUCTIVE / STANDBY / UNSCHEDULED_DOWN / UNKNOWN)
--   cell.ingest_status   delivery check per edge: events, seq range, missing seqs, edge->cloud latency
--   cell.latest_state    the newest event per edge
--   cell.kpi(from, to)   availability, utilization, MTBF, MTTR, cycle time, throughput, pass ratio, OEE
--   cell.fault_pareto(from, to)  downtime per fault code, largest first

CREATE SCHEMA IF NOT EXISTS cell;

CREATE TABLE IF NOT EXISTS cell.events (
    id          bigserial PRIMARY KEY,
    edge_id     text        NOT NULL,
    seq         bigint      NOT NULL,
    run_id      text        NOT NULL,
    kind        text        NOT NULL,
    ts_edge     timestamptz NOT NULL,                          -- when the edge read the PLC
    ts_ingested timestamptz NOT NULL DEFAULT clock_timestamp(), -- when the row was written here
    ts_source   text        NOT NULL,
    cycle_id    text,
    disk        integer,
    step        integer,
    step_name   text,
    e10         text        NOT NULL,
    data        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    regs        jsonb       NOT NULL DEFAULT '{}'::jsonb,       -- the full register snapshot behind the event
    coils       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    poll_ms     real,
    CONSTRAINT events_edge_seq UNIQUE (edge_id, seq)
);
CREATE INDEX IF NOT EXISTS events_ts       ON cell.events (ts_edge);
CREATE INDEX IF NOT EXISTS events_kind_ts  ON cell.events (kind, ts_edge);
CREATE INDEX IF NOT EXISTS events_cycle    ON cell.events (cycle_id);

-- latest retained status message of each edge (heartbeat, Last Will)
CREATE TABLE IF NOT EXISTS cell.edge_status (
    edge_id     text PRIMARY KEY,
    online      boolean,
    ts_edge     timestamptz,
    payload     jsonb NOT NULL,
    ts_received timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- messages the ingestor could not accept (bad JSON or schema), kept for inspection, never silently dropped
CREATE TABLE IF NOT EXISTS cell.ingest_rejects (
    id          bigserial PRIMARY KEY,
    ts_received timestamptz NOT NULL DEFAULT clock_timestamp(),
    topic       text,
    reason      text,
    payload     text
);

CREATE OR REPLACE VIEW cell.cycles AS
SELECT s.edge_id, s.run_id, s.cycle_id,
       (s.data->>'cycle_no')::int                         AS cycle_no,
       COALESCE((s.data->>'partial')::boolean, false)      AS partial,      -- edge started mid-cycle
       s.ts_edge                                           AS start_ts,
       e.ts_edge                                           AS end_ts,
       (e.data->>'duration_s')::numeric                    AS duration_s,
       CASE WHEN e.seq IS NOT NULL THEN e.data->>'result'
            WHEN s.run_id <> (SELECT x.run_id FROM cell.events x WHERE x.edge_id = s.edge_id
                              ORDER BY x.seq DESC LIMIT 1) THEN 'incomplete'
            ELSE 'running' END                             AS result,
       (e.data->>'wafers')::int                            AS wafers,
       (e.data->>'passed')::int                            AS passed,
       (e.data->>'rejected')::int                          AS rejected,
       s.seq AS start_seq, e.seq AS end_seq
FROM cell.events s
LEFT JOIN cell.events e
       ON e.kind = 'cycle_end' AND e.edge_id = s.edge_id AND e.cycle_id = s.cycle_id
WHERE s.kind = 'cycle_start';

CREATE OR REPLACE VIEW cell.wafers AS
SELECT w.edge_id, w.run_id, w.cycle_id, w.disk, w.seq,
       w.ts_edge                              AS start_ts,
       (w.data->>'yellow_level')::int         AS yellow_level,
       i.ts_edge                              AS inspected_ts,
       (i.data->>'result')::int               AS vision_result,      -- 1 pass, 2 reject, 3 no tape
       i.data->>'result_name'                 AS verdict
FROM cell.events w
LEFT JOIN LATERAL (
    SELECT * FROM cell.events i
    WHERE i.kind = 'inspection' AND i.edge_id = w.edge_id AND i.cycle_id = w.cycle_id AND i.disk = w.disk
    ORDER BY i.seq LIMIT 1) i ON true
WHERE w.kind = 'wafer_start';

-- One row per fault. Downtime counts only time the edge actually observed.
--   * A fault's reset is looked for in the same run (one edge session).
--   * A fault not reset when the edge stopped may still be active when the edge starts again (the PLC keeps
--     it latched). If the next run starts with the same fault code active and then resets it, that reset
--     belongs to the earlier fault: one fault, spans_edge_restart = true, down_s = observed time before the
--     stop + observed time after the start (the unobserved gap is not counted).
--   * A fault already active at an edge start with no such earlier fault is listed from the edge's start
--     (active_at_edge_start = true).
--   * A fault never reset while observed: cleared = false, down_s up to the edge's last event of that run.
DROP VIEW IF EXISTS cell.faults CASCADE;
CREATE VIEW cell.faults AS
WITH runs AS (
    SELECT edge_id, run_id, max(ts_edge) AS last_ts,
           lead(run_id) OVER (PARTITION BY edge_id ORDER BY min(seq)) AS next_run
    FROM cell.events GROUP BY edge_id, run_id
), raised AS (
    SELECT f.edge_id, f.run_id, f.cycle_id, f.disk, f.seq, f.data, f.step_name, f.ts_edge, f.regs, f.coils,
           (f.data->>'code')::int AS code, c.seq AS c_seq, c.ts_edge AS c_ts, (c.data->>'down_s')::numeric AS c_down,
           r.last_ts, r.next_run
    FROM cell.events f
    JOIN runs r ON r.edge_id = f.edge_id AND r.run_id = f.run_id
    LEFT JOIN LATERAL (
        SELECT * FROM cell.events c
        WHERE c.kind = 'fault_cleared' AND c.edge_id = f.edge_id AND c.run_id = f.run_id AND c.seq > f.seq
        ORDER BY c.seq LIMIT 1) c ON true
    WHERE f.kind = 'fault'
), at_start AS (
    SELECT c.edge_id, c.run_id, c.cycle_id, c.disk, c.seq, c.ts_edge, (c.data->>'code')::int AS code,
           COALESCE((c.data->>'down_s')::numeric, EXTRACT(EPOCH FROM c.ts_edge - s.ts_edge)::numeric) AS down_obs,
           s.seq AS s_seq, s.ts_edge AS s_ts, s.step AS s_step, s.step_name AS s_step_name, s.regs AS s_regs,
           s.coils AS s_coils
    FROM cell.events c
    JOIN LATERAL (
        SELECT * FROM cell.events s
        WHERE s.kind = 'edge_start' AND s.edge_id = c.edge_id AND s.run_id = c.run_id AND s.seq < c.seq
        ORDER BY s.seq DESC LIMIT 1) s ON true
    WHERE c.kind = 'fault_cleared'
      AND NOT EXISTS (SELECT 1 FROM cell.events f
                      WHERE f.kind = 'fault' AND f.edge_id = c.edge_id AND f.run_id = c.run_id
                        AND f.seq > s.seq AND f.seq < c.seq)
)
SELECT f.edge_id, f.run_id, f.cycle_id, f.disk, f.seq, f.code,
       f.data->>'text'                        AS text,
       f.data->>'station'                     AS station,
       (f.data->>'at_step')::int              AS at_step,
       f.step_name                            AS at_step_name,
       f.ts_edge                              AS start_ts,
       COALESCE(f.c_ts, k.ts_edge)            AS cleared_ts,
       COALESCE(f.c_down, EXTRACT(EPOCH FROM f.c_ts - f.ts_edge)::numeric,
                EXTRACT(EPOCH FROM f.last_ts - f.ts_edge)::numeric + COALESCE(k.down_obs, 0)) AS down_s,
       f.regs, f.coils,
       (f.c_seq IS NOT NULL OR k.seq IS NOT NULL) AS cleared,
       false                                  AS active_at_edge_start,
       (f.c_seq IS NULL AND k.seq IS NOT NULL) AS spans_edge_restart
FROM raised f
LEFT JOIN LATERAL (
    SELECT * FROM at_start a
    WHERE f.c_seq IS NULL AND a.edge_id = f.edge_id AND a.run_id = f.next_run AND a.code = f.code
    ORDER BY a.seq LIMIT 1) k ON true
UNION ALL
SELECT a.edge_id, a.run_id, a.cycle_id, a.disk, a.s_seq, a.code,
       (SELECT t.data->>'text' FROM cell.events t WHERE t.kind = 'fault' AND (t.data->>'code')::int = a.code LIMIT 1),
       NULL::text, a.s_step, a.s_step_name, a.s_ts, a.ts_edge, a.down_obs, a.s_regs, a.s_coils,
       true, true, false
FROM at_start a
WHERE NOT EXISTS (SELECT 1 FROM raised f
                  WHERE f.c_seq IS NULL AND f.edge_id = a.edge_id AND f.next_run = a.run_id AND f.code = a.code);

-- Each event's e10 state holds until the edge's next event in time (ts_edge; equal times in seq order). Not seq
-- order: an 'image' event is stamped with its capture time, just before the inspection sent ahead of it, and events
-- derived afterwards from a raw log (e.g. backfilled 'delivery' events) get a high seq but the time they describe.
-- In seq order those made overlapping and negative intervals. The newest event holds until now if the edge is
-- online (retained status), else until its last heartbeat. Across an edge restart (new run_id) no claim is made
-- for the gap.
CREATE OR REPLACE VIEW cell.e10_intervals AS
SELECT x.edge_id, x.run_id, x.seq, x.e10, x.ts_edge AS start_ts,
       CASE WHEN x.next_ts IS NULL AND st.online THEN clock_timestamp()
            WHEN x.next_ts IS NULL THEN GREATEST(x.ts_edge, COALESCE(st.ts_edge, x.ts_edge))
            WHEN x.next_run <> x.run_id THEN x.ts_edge
            ELSE x.next_ts END AS end_ts
FROM (SELECT e.edge_id, e.run_id, e.seq, e.e10, e.ts_edge,
             lead(e.ts_edge) OVER w AS next_ts,
             lead(e.run_id)  OVER w AS next_run
      FROM cell.events e
      WINDOW w AS (PARTITION BY e.edge_id ORDER BY e.ts_edge, e.seq)) x
LEFT JOIN cell.edge_status st ON st.edge_id = x.edge_id;

CREATE OR REPLACE VIEW cell.ingest_status AS
SELECT edge_id,
       count(*)                                  AS events,
       min(seq)                                  AS min_seq,
       max(seq)                                  AS max_seq,
       max(seq) - min(seq) + 1 - count(*)        AS missing_seqs,
       max(ts_ingested)                          AS last_ingested,
       percentile_cont(0.5)  WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM ts_ingested - ts_edge)) AS latency_p50_s,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM ts_ingested - ts_edge)) AS latency_p95_s
FROM cell.events
GROUP BY edge_id;

CREATE OR REPLACE VIEW cell.latest_state AS
SELECT DISTINCT ON (edge_id) edge_id, seq, ts_edge, kind, cycle_id, disk, step, step_name, e10,
       (regs->>'fault_code')::int AS fault_code, (regs->>'pass_count')::int AS pass_count,
       (regs->>'reject_count')::int AS reject_count
FROM cell.events
ORDER BY edge_id, seq DESC;

-- KPIs over a time window. Definitions follow ISO 22400-2 as far as Modbus shows the cell:
--   known_s       time in PRODUCTIVE + STANDBY + UNSCHEDULED_DOWN (UNKNOWN = PLC not answering, excluded)
--   availability  (known_s - down_s) / known_s       share of the time the cell was not faulted (idle counts as available)
--   utilization   productive_s / known_s             share of the time a cycle was running
--   mtbf_s        productive_s / faults              mean running time between faults
--   mttr_s        mean time from fault to reset, over faults the edge saw both start and reset
--   pass_ratio    passed / (passed + rejected)       camera verdicts (no-tape wafers are faults)
-- OEE index (ISO 22400-2: availability x effectiveness x quality ratio), with
--   planned busy time = PRODUCTIVE + UNSCHEDULED_DOWN (STANDBY = nobody asked for wafers: not planned time)
--   oee_availability  productive_s / (productive_s + down_s)
--   performance       p_ideal_wafer_s x wafers_produced / productive_s   (not capped: > 1 means the ideal is too slow)
--   quality           wafers_passed / wafers_produced                    (produced = the camera gave a verdict)
--   oee               oee_availability x performance x quality
-- p_ideal_wafer_s defaults to 41.0 s: half of the fastest complete two-wafer cycle measured on bench 3 (82.0 s,
-- 2026-12-01). It is a parameter, not a measurement of the cell's design rate.
DROP FUNCTION IF EXISTS cell.kpi(timestamptz, timestamptz, text);
DROP FUNCTION IF EXISTS cell.kpi(timestamptz, timestamptz, text, numeric);
CREATE FUNCTION cell.kpi(p_from timestamptz, p_to timestamptz, p_edge text DEFAULT 'edge01',
                         p_ideal_wafer_s numeric DEFAULT 41.0)
RETURNS TABLE (t_from timestamptz, t_to timestamptz,
               productive_s numeric, standby_s numeric, down_s numeric, unknown_s numeric, known_s numeric,
               availability numeric, utilization numeric,
               faults bigint, mtbf_s numeric, mttr_s numeric,
               cycles_ok bigint, cycles_faulted bigint, mean_cycle_s numeric,
               wafers_passed bigint, wafers_rejected bigint, wafers_no_tape bigint,
               pass_ratio numeric, wafers_per_hour numeric,
               wafers_produced bigint, ideal_wafer_s numeric,
               oee_availability numeric, performance numeric, quality numeric, oee numeric)
LANGUAGE sql STABLE AS $$
WITH iv AS (
    SELECT i.e10, GREATEST(i.start_ts, p_from) AS s, LEAST(i.end_ts, p_to) AS e
    FROM cell.e10_intervals i
    WHERE i.edge_id = p_edge AND i.end_ts > p_from AND i.start_ts < p_to
), t AS (
    SELECT COALESCE(SUM(EXTRACT(EPOCH FROM e - s)) FILTER (WHERE e10 = 'PRODUCTIVE'), 0)::numeric       AS prod,
           COALESCE(SUM(EXTRACT(EPOCH FROM e - s)) FILTER (WHERE e10 = 'STANDBY'), 0)::numeric          AS stby,
           COALESCE(SUM(EXTRACT(EPOCH FROM e - s)) FILTER (WHERE e10 = 'UNSCHEDULED_DOWN'), 0)::numeric AS down,
           COALESCE(SUM(EXTRACT(EPOCH FROM e - s)) FILTER (WHERE e10 = 'UNKNOWN'), 0)::numeric          AS unkn
    FROM iv WHERE e > s
), f AS (
    SELECT count(*) AS n, avg(down_s) FILTER (WHERE cleared AND NOT active_at_edge_start AND NOT spans_edge_restart) AS mttr
    FROM cell.faults  -- MTTR: only faults seen from start to reset without a gap
    WHERE edge_id = p_edge AND start_ts >= p_from AND start_ts < p_to
), c AS (
    SELECT count(*) FILTER (WHERE result = 'ok')    AS ok,
           count(*) FILTER (WHERE result = 'fault') AS faulted,
           avg(duration_s) FILTER (WHERE result = 'ok' AND NOT partial) AS mean_s
    FROM cell.cycles WHERE edge_id = p_edge AND start_ts >= p_from AND start_ts < p_to
      AND (wafers IS NULL OR wafers > 0 OR result = 'fault')   -- a homing-only START is not a production cycle
), w AS (
    SELECT count(*) FILTER (WHERE vision_result = 1) AS passed,
           count(*) FILTER (WHERE vision_result = 2) AS rejected,
           count(*) FILTER (WHERE vision_result = 3) AS no_tape
    FROM cell.wafers WHERE edge_id = p_edge AND inspected_ts >= p_from AND inspected_ts < p_to
), o AS (
    SELECT CASE WHEN t.prod + t.down > 0 THEN t.prod / (t.prod + t.down) END                          AS a,
           CASE WHEN t.prod > 0 THEN p_ideal_wafer_s * (w.passed + w.rejected + w.no_tape) / t.prod END  AS p,
           CASE WHEN w.passed + w.rejected + w.no_tape > 0
                THEN w.passed::numeric / (w.passed + w.rejected + w.no_tape) END                       AS q
    FROM t, w
)
SELECT p_from, p_to,
       round(t.prod, 1), round(t.stby, 1), round(t.down, 1), round(t.unkn, 1),
       round(t.prod + t.stby + t.down, 1),
       CASE WHEN t.prod + t.stby + t.down > 0 THEN round(1 - t.down / (t.prod + t.stby + t.down), 4) END,
       CASE WHEN t.prod + t.stby + t.down > 0 THEN round(t.prod / (t.prod + t.stby + t.down), 4) END,
       f.n,
       CASE WHEN f.n > 0 THEN round(t.prod / f.n, 1) END,
       round(f.mttr, 1),
       c.ok, c.faulted, round(c.mean_s, 1),
       w.passed, w.rejected, w.no_tape,
       CASE WHEN w.passed + w.rejected > 0 THEN round(w.passed::numeric / (w.passed + w.rejected), 4) END,
       CASE WHEN t.prod + t.stby + t.down > 0
            THEN round((w.passed + w.rejected) * 3600.0 / (t.prod + t.stby + t.down), 1) END,
       w.passed + w.rejected + w.no_tape, p_ideal_wafer_s,
       round(o.a, 4), round(o.p, 4), round(o.q, 4), round(o.a * o.p * o.q, 4)
FROM t, f, c, w, o;
$$;

-- Downtime Pareto: which fault codes cost the most time in a window, largest first.
--   down_s    time from each fault to its reset (cell.faults), cut at the end of the window.
--             It includes the time people needed to notice, fix and reset: that is what the line lost.
--   share     this code's down_s / all down_s;  cumulative_share  running total, largest first
--   wafers_lost_at_ideal_rate  down_s / p_ideal_wafer_s: wafers the cell could have made in that time at the
--             ideal rate (an estimate from a parameter, not a count)
DROP FUNCTION IF EXISTS cell.fault_pareto(timestamptz, timestamptz, text, numeric);
CREATE FUNCTION cell.fault_pareto(p_from timestamptz, p_to timestamptz, p_edge text DEFAULT 'edge01',
                                  p_ideal_wafer_s numeric DEFAULT 41.0)
RETURNS TABLE (code int, text text, faults bigint, down_s numeric, share numeric, cumulative_share numeric,
               mean_down_s numeric, wafers_lost_at_ideal_rate numeric)
LANGUAGE sql STABLE AS $$
WITH d AS (
    SELECT f.code, max(f.text) AS text, count(*) AS n,
           SUM(EXTRACT(EPOCH FROM LEAST(f.start_ts + f.down_s * interval '1 second', p_to) - f.start_ts))::numeric
               AS down
    FROM cell.faults f
    WHERE f.edge_id = p_edge AND f.start_ts >= p_from AND f.start_ts < p_to
    GROUP BY f.code
), r AS (
    SELECT d.*, SUM(d.down) OVER () AS total,
           SUM(d.down) OVER (ORDER BY d.down DESC, d.code ROWS UNBOUNDED PRECEDING) AS running
    FROM d
)
SELECT r.code, r.text, r.n, round(r.down, 1),
       CASE WHEN r.total > 0 THEN round(r.down / r.total, 4) END,
       CASE WHEN r.total > 0 THEN round(r.running / r.total, 4) END,
       round(r.down / r.n, 1),
       round(r.down / p_ideal_wafer_s, 1)
FROM r
ORDER BY r.down DESC, r.code;
$$;

-- One row per wafer image: the camera frame the edge took when the wafer was under the inspection camera,
-- next to the PLC's verdict (the cell's colour check) and the edge AI's answer (the Isaac-Sim-trained model).
--   blob          path in the private Azure container (the hub stores it under the device id)
--   agree         PLC verdict = AI answer (null while either is missing, e.g. a faulted wafer had no verdict)
--   needs_review  the AI disagrees, or is unsure (confidence below 0.80): a person should look at the image
CREATE OR REPLACE VIEW cell.wafer_images AS
SELECT w.edge_id, w.run_id, w.cycle_id, w.disk, w.start_ts, w.yellow_level,
       w.vision_result                                   AS plc_result,
       w.verdict                                         AS plc_verdict,
       i.seq                                             AS image_seq,
       i.ts_edge                                         AS captured_ts,
       (i.data->>'trigger_step')::int                    AS trigger_step,
       i.data->>'blob'                                   AS blob,
       i.data->>'sha256'                                 AS sha256,
       (i.data->>'bytes')::int                           AS bytes,
       i.data->'model'->>'label'                         AS ai_label,
       (i.data->'model'->>'vision_result')::int          AS ai_result,
       (i.data->'model'->>'confidence')::numeric         AS ai_confidence,
       i.data->'model'->>'model'                         AS ai_model,
       i.data->'model'->>'model_sha256'                  AS ai_model_sha256,
       CASE WHEN w.vision_result IS NULL OR i.data->'model' IS NULL THEN NULL
            ELSE w.vision_result = (i.data->'model'->>'vision_result')::int END AS agree,
       CASE WHEN i.data->'model' IS NULL THEN NULL
            ELSE (w.vision_result IS NOT NULL AND w.vision_result <> (i.data->'model'->>'vision_result')::int)
                 OR (i.data->'model'->>'confidence')::numeric < 0.80 END       AS needs_review
FROM cell.wafers w
JOIN LATERAL (
    SELECT * FROM cell.events i
    WHERE i.kind = 'image' AND i.edge_id = w.edge_id AND i.cycle_id = w.cycle_id AND i.disk = w.disk
    ORDER BY i.seq LIMIT 1) i ON true;

-- Delivery check: one row per Pro 600 sort, decided at the edge (wafercell/derive.py).
--   delivered      a sensor of the target rack switched on during the sort
--   not_confirmed  none did: the PLC still counted the wafer as sorted (a silent failure)
--   cant_verify    the rack already showed a wafer, a fault interrupted the sort, or the PLC was lost
-- fell_back is evidence only: the carrier sensor saw the wafer again after the Pro 600 lifted it.
CREATE OR REPLACE VIEW cell.deliveries AS
SELECT d.edge_id, d.run_id, d.cycle_id, d.disk, d.seq,
       d.ts_edge                              AS decided_ts,
       d.data->>'target'                      AS target_rack,
       d.data->>'result'                      AS result,
       d.data->>'reason'                      AS reason,
       d.data->>'rack_sensor'                 AS rack_sensor,
       (d.data->>'after_s')::numeric          AS after_s,
       (d.data->>'fell_back')::boolean        AS fell_back,
       (d.data->>'fell_back_s')::numeric      AS fell_back_s,
       w.verdict                              AS plc_verdict
FROM cell.events d
LEFT JOIN cell.wafers w ON w.edge_id = d.edge_id AND w.cycle_id = d.cycle_id AND w.disk = d.disk
WHERE d.kind = 'delivery';
