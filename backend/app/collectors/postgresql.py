# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL collectors. The monitoring session is read-only (default_transaction_read_only)."""
import re
import psycopg
from psycopg.rows import dict_row
from .connections import fetch_all, fetch_one, try_fetch
from .own_queries import is_own_query

_QUERY_SQL = """
SELECT s.queryid::text AS digest, min(s.query) AS query_text, sum(s.calls) AS calls,
       sum(s.{total}) AS total_ms, sum(s.rows) AS rows_returned,
       sum(s.shared_blks_read) AS blks_read, sum(s.shared_blks_hit) AS blks_hit,
       sum(s.temp_blks_written) AS temp_blks
FROM pg_stat_statements s
WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND s.queryid IS NOT NULL AND s.query IS NOT NULL
GROUP BY s.queryid
ORDER BY sum(s.{total}) DESC
LIMIT 1000
"""


def collect_queries(conn):
    try:
        rows = fetch_all(conn, _QUERY_SQL.format(total="total_exec_time"))
    except psycopg.errors.UndefinedColumn:  # PostgreSQL 12 and older
        rows = fetch_all(conn, _QUERY_SQL.format(total="total_time"))
    except psycopg.errors.UndefinedTable:
        raise RuntimeError("pg_stat_statements is not installed in this database. Run CREATE EXTENSION pg_stat_statements; "
                           "(it must also be listed in shared_preload_libraries).")
    out = []
    for r in rows:
        if is_own_query(r["query_text"]):
            continue  # this app's own monitoring statements
        out.append({
            "qkey": r["digest"], "digest": r["digest"], "schema_name": None, "query_text": r["query_text"],
            "sample_text": None, "first_seen": None, "last_seen": None,
            "calls": float(r["calls"] or 0), "total_ms": float(r["total_ms"] or 0), "lock_ms": None,
            "rows_examined": None, "rows_returned": float(r["rows_returned"] or 0), "rows_affected": None,
            "no_index_used": None, "no_good_index_used": None,
            "tmp_disk_tables": float(r["temp_blks"] or 0), "select_scan": None, "sort_rows": None,
            "extra": {"blks_read": float(r["blks_read"] or 0), "blks_hit": float(r["blks_hit"] or 0)},
        })
    return out


CONFIG_VARS = ("server_version", "max_connections", "shared_buffers", "work_mem", "maintenance_work_mem",
               "effective_cache_size", "random_page_cost", "effective_io_concurrency", "max_wal_size",
               "checkpoint_timeout", "autovacuum", "autovacuum_vacuum_scale_factor", "autovacuum_max_workers",
               "deadlock_timeout", "lock_timeout", "statement_timeout", "idle_in_transaction_session_timeout",
               "default_statistics_target", "jit", "max_parallel_workers_per_gather", "wal_level", "shared_preload_libraries",
               "track_io_timing", "log_min_duration_statement", "huge_pages", "max_worker_processes")


def collect_health(conn):
    d = fetch_one(conn, """
        SELECT sum(xact_commit) AS commits, sum(xact_rollback) AS rollbacks, sum(blks_read) AS blks_read,
               sum(blks_hit) AS blks_hit, sum(tup_returned) AS tup_returned,
               sum(tup_inserted + tup_updated + tup_deleted) AS tup_written, sum(temp_files) AS temp_files,
               sum(temp_bytes) AS temp_bytes, sum(deadlocks) AS deadlocks
        FROM pg_stat_database WHERE datname IS NOT NULL""")
    a = fetch_one(conn, """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE state = 'active') AS active,
               count(*) FILTER (WHERE state LIKE 'idle in transaction%%') AS idle_in_txn,
               count(*) FILTER (WHERE state = 'active' AND now() - query_start > interval '30 seconds') AS long_running,
               count(*) FILTER (WHERE wait_event_type = 'Lock') AS blocked,
               COALESCE(EXTRACT(EPOCH FROM max(now() - xact_start)), 0) AS oldest_xact_sec,
               COALESCE(EXTRACT(EPOCH FROM max(now() - query_start) FILTER (WHERE state = 'active')), 0) AS longest_query_sec
        FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()""")
    m = fetch_one(conn, """
        SELECT current_setting('max_connections')::int AS max_connections,
               EXTRACT(EPOCH FROM now() - pg_postmaster_start_time()) AS uptime_sec,
               pg_database_size(current_database()) AS db_size_bytes""")
    f = lambda row, k: float(row[k] or 0) if row and row.get(k) is not None else 0.0
    raw = {
        "ops": f(d, "commits") + f(d, "rollbacks"), "commits": f(d, "commits"), "rollbacks": f(d, "rollbacks"),
        "rows_read": f(d, "tup_returned"), "rows_written": f(d, "tup_written"),
        "cache_reads": f(d, "blks_read"), "cache_requests": f(d, "blks_read") + f(d, "blks_hit"),
        "tmp_disk": f(d, "temp_files"), "temp_bytes": f(d, "temp_bytes"), "deadlocks": f(d, "deadlocks"),
        "connections": f(a, "total") + 1, "active_sessions": f(a, "active"), "idle_in_txn": f(a, "idle_in_txn"),
        "long_running": f(a, "long_running"), "blocked_sessions": f(a, "blocked"),
        "oldest_xact_sec": f(a, "oldest_xact_sec"), "longest_query_sec": f(a, "longest_query_sec"),
        "max_connections": f(m, "max_connections"), "uptime_sec": f(m, "uptime_sec"), "db_size_bytes": f(m, "db_size_bytes"),
    }
    lag = try_fetch(conn, """
        SELECT CASE WHEN pg_is_in_recovery() THEN EXTRACT(EPOCH FROM now() - pg_last_xact_replay_timestamp())
                    ELSE (SELECT EXTRACT(EPOCH FROM max(replay_lag)) FROM pg_stat_replication) END AS lag""")
    if lag and lag[0]["lag"] is not None:
        raw["replication_lag_sec"] = float(lag[0]["lag"])
    cp = try_fetch(conn, "SELECT num_requested AS req, num_timed AS timed FROM pg_stat_checkpointer") or \
        try_fetch(conn, "SELECT checkpoints_req AS req, checkpoints_timed AS timed FROM pg_stat_bgwriter")
    if cp:
        raw["checkpoints_req"] = float(cp[0]["req"] or 0)
        raw["checkpoints_timed"] = float(cp[0]["timed"] or 0)
    settings = {r["name"]: r["value"] for r in try_fetch(
        conn, "SELECT name, current_setting(name) AS value FROM pg_settings WHERE name = ANY(%s)", (list(CONFIG_VARS),), default=[])}
    return raw, {"variables": settings, "version": settings.get("server_version")}


def live_activity(conn):
    sessions = try_fetch(conn, """
        SELECT pid AS id, usename AS user, client_addr::text AS client, datname AS db, state,
               wait_event_type, wait_event, EXTRACT(EPOCH FROM now() - query_start)::int AS seconds,
               EXTRACT(EPOCH FROM now() - xact_start)::int AS xact_seconds, left(query, 2000) AS query
        FROM pg_stat_activity
        WHERE backend_type = 'client backend' AND pid <> pg_backend_pid() AND state IS DISTINCT FROM 'idle'
        ORDER BY query_start NULLS LAST LIMIT 200""", default=[])
    return {"sessions": [dict(s) for s in sessions], "lock_waits": lock_waits(conn)}


def lock_waits(conn):
    waits = try_fetch(conn, """
        SELECT a.pid AS waiting_id, left(a.query, 500) AS waiting_query, b.pid AS blocking_id,
               left(b.query, 500) AS blocking_query, b.state AS blocking_state,
               EXTRACT(EPOCH FROM now() - a.query_start)::int AS wait_seconds
        FROM pg_stat_activity a
        CROSS JOIN LATERAL unnest(pg_blocking_pids(a.pid)) AS bp(pid)
        JOIN pg_stat_activity b ON b.pid = bp.pid
        LIMIT 100""", default=[])
    return [dict(w) for w in waits]


def replication_status(conn):
    """Standby: WAL receiver and replay lag. Primary: connected standbys and replication slots."""
    out = {"role": "standalone", "channels": [], "replicas": [], "slots": []}
    rec = try_fetch(conn, "SELECT pg_is_in_recovery() AS r", default=[{"r": False}])[0]["r"]
    if rec:
        w = try_fetch(conn, """
            SELECT status, sender_host, sender_port, EXTRACT(EPOCH FROM now() - last_msg_receipt_time) AS last_msg_sec
            FROM pg_stat_wal_receiver""", default=[])
        lag = try_fetch(conn, "SELECT EXTRACT(EPOCH FROM now() - pg_last_xact_replay_timestamp()) AS lag, "
                              "pg_last_wal_receive_lsn() = pg_last_wal_replay_lsn() AS caught_up", default=[{}])[0]
        r = w[0] if w else {}
        out["role"] = "replica"
        out["channels"].append({"channel": "", "source": f"{r.get('sender_host') or '?'}:{r.get('sender_port') or ''}",
                                "io_running": "Yes" if r.get("status") == "streaming" else (r.get("status") or "No"),
                                "sql_running": "Yes", "state": r.get("status") or "not connected to a primary",
                                "lag_sec": None if lag.get("caught_up") else (float(lag["lag"]) if lag.get("lag") is not None else None),
                                "last_msg_sec": float(r["last_msg_sec"]) if r.get("last_msg_sec") is not None else None,
                                "last_io_error": None if r else "No WAL receiver: the standby is not streaming from a primary.",
                                "last_sql_error": None})
        return out
    reps = try_fetch(conn, """
        SELECT application_name, client_addr::text AS client, state, sync_state,
               EXTRACT(EPOCH FROM replay_lag) AS replay_lag_sec, pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS lag_bytes
        FROM pg_stat_replication""", default=[])
    out["replicas"] = [{"client": r["client"] or r["application_name"], "name": r["application_name"], "state": r["state"],
                        "sync_state": r["sync_state"],
                        "lag_sec": float(r["replay_lag_sec"]) if r["replay_lag_sec"] is not None else None,
                        "lag_bytes": float(r["lag_bytes"]) if r["lag_bytes"] is not None else None} for r in reps]
    slots = try_fetch(conn, """
        SELECT slot_name, slot_type, active, pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn) AS retained_bytes
        FROM pg_replication_slots""", default=[])
    out["slots"] = [{"name": s["slot_name"], "type": s["slot_type"], "active": s["active"],
                     "retained_bytes": float(s["retained_bytes"]) if s["retained_bytes"] is not None else None} for s in slots]
    if out["replicas"] or out["slots"]:
        out["role"] = "source"
    return out


# Session-level settings (and the ones this app's own connection sets) are left out of drift tracking.
_SESSION_SETTINGS = {"application_name", "statement_timeout", "lock_timeout", "default_transaction_read_only",
                     "transaction_isolation", "transaction_read_only", "transaction_deferrable", "is_superuser",
                     "session_authorization", "role", "client_encoding", "plan_cache_mode", "search_path",
                     "pg_stat_statements.track", "in_hot_standby"}


def full_settings(conn):
    return {r["name"]: str(r["value"]) for r in fetch_all(conn, "SELECT name, current_setting(name) AS value FROM pg_settings")
            if r["name"] not in _SESSION_SETTINGS}


def collect_schema(conn, schemas=None):
    rows = fetch_all(conn, """
        SELECT c.oid, n.nspname AS schema, c.relname AS name, c.relkind,
               GREATEST(c.reltuples, 0)::bigint AS reltuples, pg_relation_size(c.oid) AS data_bytes,
               pg_indexes_size(c.oid) AS index_bytes, s.seq_scan, s.seq_tup_read, s.idx_scan, s.n_live_tup,
               s.n_dead_tup, s.n_tup_ins, s.n_tup_upd, s.n_tup_del, s.last_autovacuum, s.last_vacuum,
               s.last_autoanalyze, s.last_analyze
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
        WHERE c.relkind IN ('r','p','m') AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%%' AND n.nspname NOT LIKE 'pg_temp%%'
        ORDER BY pg_relation_size(c.oid) DESC LIMIT 3000""")
    tables, by_oid = [], {}
    for r in rows:
        t = {"schema": r["schema"], "name": r["name"], "engine": {"r": "table", "p": "partitioned", "m": "matview"}[r["relkind"]],
             "rows": int(max(r["reltuples"] or 0, r["n_live_tup"] or 0)), "data_bytes": int(r["data_bytes"] or 0),
             "index_bytes": int(r["index_bytes"] or 0), "columns": [], "indexes": [], "foreign_keys": [],
             "stats": {k: (float(r[k]) if r[k] is not None and not hasattr(r[k], "isoformat") else (r[k].isoformat() if r[k] else None))
                       for k in ("seq_scan", "seq_tup_read", "idx_scan", "n_live_tup", "n_dead_tup", "n_tup_ins",
                                 "n_tup_upd", "n_tup_del", "last_autovacuum", "last_vacuum", "last_autoanalyze", "last_analyze")}}
        t["stats"]["writes"] = sum(t["stats"].get(k) or 0 for k in ("n_tup_ins", "n_tup_upd", "n_tup_del"))
        tables.append(t)
        by_oid[r["oid"]] = t
    oids = list(by_oid)
    attnames = {}
    if oids:
        for r in fetch_all(conn, """
                SELECT a.attrelid AS oid, a.attnum, a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type,
                       t.typname AS base_type, NOT a.attnotnull AS nullable
                FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
                WHERE a.attrelid = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY a.attrelid, a.attnum""", (oids,)):
            by_oid[r["oid"]]["columns"].append({"name": r["name"], "type": r["type"], "base_type": r["base_type"],
                                                "nullable": r["nullable"], "ndv": None})
            attnames[(r["oid"], r["attnum"])] = r["name"]
        lookup = {(t["schema"], t["name"]): t for t in tables}
        for r in try_fetch(conn, "SELECT schemaname, tablename, attname, n_distinct FROM pg_stats "
                                 "WHERE schemaname NOT IN ('pg_catalog','information_schema')", default=[]):
            t = lookup.get((r["schemaname"], r["tablename"]))
            if not t or r["n_distinct"] is None:
                continue
            nd = float(r["n_distinct"])
            ndv = nd if nd > 0 else -nd * max(t["rows"], 1)
            for c in t["columns"]:
                if c["name"] == r["attname"]:
                    c["ndv"] = ndv
        idx_sql = """
            SELECT i.indrelid AS oid, ic.relname AS name, i.indisunique AS is_unique, i.indisprimary AS is_primary,
                   {nkey} AS nkey, i.indkey::int2[] AS keys, (i.indpred IS NOT NULL) AS partial,
                   am.amname AS method, pg_get_indexdef(i.indexrelid) AS definition,
                   pg_relation_size(i.indexrelid) AS size_bytes, COALESCE(s.idx_scan, 0) AS scans, i.indisvalid AS valid,
                   EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid AND k.conrelid = i.indrelid) AS is_constraint
            FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid JOIN pg_am am ON am.oid = ic.relam
            LEFT JOIN pg_stat_user_indexes s ON s.indexrelid = i.indexrelid
            WHERE i.indrelid = ANY(%s)"""
        try:
            idx_rows = fetch_all(conn, idx_sql.format(nkey="i.indnkeyatts"), (oids,))
        except psycopg.errors.UndefinedColumn:
            idx_rows = fetch_all(conn, idx_sql.format(nkey="i.indnatts"), (oids,))
        for r in idx_rows:
            names = [attnames.get((r["oid"], k), "(expr)") if k != 0 else "(expr)" for k in (r["keys"] or [])]
            nkey = r["nkey"] or len(names)
            by_oid[r["oid"]]["indexes"].append({
                "name": r["name"], "columns": names[:nkey], "include": names[nkey:], "unique": r["is_unique"],
                "primary": r["is_primary"], "partial": r["partial"], "expression": "(expr)" in names[:nkey],
                "method": r["method"], "definition": r["definition"], "size_bytes": int(r["size_bytes"] or 0),
                "scans": float(r["scans"] or 0), "valid": r["valid"], "constraint": r["is_constraint"], "visible": True})
        for r in try_fetch(conn, "SELECT conrelid AS oid, conname, conkey FROM pg_constraint WHERE contype = 'f' AND conrelid = ANY(%s)",
                           (oids,), default=[]):
            by_oid[r["oid"]]["foreign_keys"].append({"name": r["conname"],
                                                     "columns": [attnames.get((r["oid"], k), "?") for k in (r["conkey"] or [])]})
    for t in tables:
        t["has_pk"] = any(i["primary"] for i in t["indexes"])
    info = fetch_one(conn, """
        SELECT current_setting('server_version') AS version, current_setting('server_version_num')::int AS version_num,
               EXTRACT(EPOCH FROM now() - GREATEST(
                   COALESCE((SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()), pg_postmaster_start_time()),
                   CASE WHEN current_setting('server_version_num')::int < 150000 THEN pg_postmaster_start_time() ELSE '-infinity'::timestamptz END
               )) / 86400 AS stats_age_days""")
    hypo = try_fetch(conn, "SELECT extversion FROM pg_extension WHERE extname = 'hypopg'", default=[])
    return {"engine": "postgresql", "version": info["version"], "version_num": info["version_num"],
            "stats_age_days": float(info["stats_age_days"] or 0), "hypopg": hypo[0]["extversion"] if hypo else None,
            "tables": tables}


def explain(conn, sql, version_num, hypo_index_sql=None):
    """Planner estimate for one SELECT without running it. Normalized pg_stat_statements text
    has $n parameters: PG16+ plans it with GENERIC_PLAN, older versions via PREPARE with a
    forced generic plan. Optionally adds one hypothetical index (hypopg) first."""
    params = max([int(x) for x in re.findall(r"\$(\d+)", sql)] or [0])
    with conn.cursor() as cur:
        hypo_name = None
        try:
            if hypo_index_sql:
                cur.execute("SELECT indexname FROM hypopg_create_index(%s)", (hypo_index_sql,))
                hypo_name = cur.fetchone()["indexname"]
            if params == 0:
                cur.execute("EXPLAIN (FORMAT JSON) " + sql)
                plan = cur.fetchone()
            elif version_num >= 160000:
                cur.execute("EXPLAIN (FORMAT JSON, GENERIC_PLAN) " + sql)
                plan = cur.fetchone()
            else:
                cur.execute("SET plan_cache_mode = force_generic_plan")
                cur.execute("PREPARE dpa_stmt AS " + sql)
                try:
                    cur.execute("EXPLAIN (FORMAT JSON) EXECUTE dpa_stmt(" + ",".join(["NULL"] * params) + ")")
                    plan = cur.fetchone()
                finally:
                    cur.execute("DEALLOCATE dpa_stmt")
                    cur.execute("RESET plan_cache_mode")
        finally:
            if hypo_index_sql:
                try:
                    cur.execute("SELECT hypopg_reset()")
                except Exception:
                    pass
    doc = list(plan.values())[0]
    if isinstance(doc, str):
        import json
        doc = json.loads(doc)
    return doc[0]["Plan"], hypo_name


def collect_postgresql(host, port, username, password, database_name):
    """Kept for compatibility with v0.1 callers."""
    if not database_name:
        raise ValueError("PostgreSQL requires a database name for pg_stat_statements.")
    conn = psycopg.connect(host=host, port=port, user=username, password=password, dbname=database_name,
                           connect_timeout=8, row_factory=dict_row, autocommit=True)
    try:
        return collect_queries(conn)
    finally:
        conn.close()
