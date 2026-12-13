# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""One collection cycle for a server: query statistics (with deltas), health metrics, anomalies,
and a periodic schema inventory. Used by the scheduler and the 'Collect now' button."""
import json
from datetime import datetime, timedelta
from .storage import db, iso, utcnow
from .collectors.connections import connect
from .collectors import mysql as my, postgresql as pg
from . import health
from .config import SCHEMA_REFRESH_HOURS

STAT_COLS = ("calls", "total_ms", "lock_ms", "rows_examined", "rows_returned", "rows_affected", "no_index_used",
             "no_good_index_used", "tmp_disk_tables", "select_scan", "sort_rows")


def engine_module(server):
    if server["db_type"] == "sqlserver":
        from .collectors import sqlserver
        return sqlserver
    return my if server["db_type"] == "mysql" else pg


def get_server(server_id):
    with db() as c:
        row = c.execute("SELECT * FROM servers WHERE id=?", (server_id,)).fetchone()
    return dict(row) if row else None


def store_queries(server_id, rows, now, reset=False):
    """Save cumulative totals and the change since the previous collection. Returns the summed
    change across all patterns (for the average-query-time metric)."""
    totals = {"calls": 0.0, "total_ms": 0.0}
    with db() as c:
        prev = {r["qkey"]: r for r in c.execute("SELECT * FROM query_stats WHERE server_id=?", (server_id,)).fetchall()}
        last = c.execute("SELECT last_collected_at FROM servers WHERE id=?", (server_id,)).fetchone()
        interval = None
        if last and last["last_collected_at"]:
            interval = (now - datetime.fromisoformat(last["last_collected_at"])).total_seconds()
        for r in rows:
            p = prev.get(r["qkey"])
            if p is not None:
                if reset or (r["calls"] or 0) < (p["calls"] or 0):
                    delta = {k: r.get(k) for k in ("calls", "total_ms", "rows_examined", "rows_returned", "no_index_used")}
                else:
                    delta = {k: (None if r.get(k) is None or p[k] is None else r[k] - p[k])
                             for k in ("calls", "total_ms", "rows_examined", "rows_returned", "no_index_used")}
                if delta["calls"]:
                    c.execute("INSERT INTO query_deltas(server_id,qkey,collected_at,interval_sec,calls,total_ms,rows_examined,rows_returned,no_index_used) "
                              "VALUES(?,?,?,?,?,?,?,?,?)", (server_id, r["qkey"], iso(now), interval, delta["calls"],
                                                            delta["total_ms"], delta["rows_examined"], delta["rows_returned"],
                                                            delta["no_index_used"]))
                    totals["calls"] += delta["calls"] or 0
                    totals["total_ms"] += delta["total_ms"] or 0
            c.execute(f"""INSERT INTO query_stats(server_id,qkey,digest,schema_name,query_text,sample_text,first_seen,last_seen,
                          {','.join(STAT_COLS)},extra) VALUES(?,?,?,?,?,?,?,?,{','.join('?' * len(STAT_COLS))},?)
                          ON CONFLICT(server_id,qkey) DO UPDATE SET query_text=excluded.query_text,
                          sample_text=COALESCE(excluded.sample_text, query_stats.sample_text), last_seen=excluded.last_seen,
                          {','.join(f'{k}=excluded.{k}' for k in STAT_COLS)}, extra=excluded.extra""",
                      (server_id, r["qkey"], r.get("digest"), r.get("schema_name"), r.get("query_text"), r.get("sample_text"),
                       r.get("first_seen") or iso(now), r.get("last_seen") or iso(now), *[r.get(k) for k in STAT_COLS],
                       json.dumps(r.get("extra") or {})))
    return totals


def collect_server(server_id, with_schema=None):
    """Run one cycle. Raises on connection failure after recording the error."""
    server = get_server(server_id)
    if not server:
        raise ValueError("Server not found")
    mod, now = engine_module(server), utcnow()
    try:
        with connect(server) as conn:
            raw, info = mod.collect_health(conn)
            with db() as c:
                prev = c.execute("SELECT collected_at, raw FROM health_samples WHERE server_id=? ORDER BY id DESC LIMIT 1",
                                 (server_id,)).fetchone()
            prev_raw, dt = None, None
            if prev:
                prev_raw = json.loads(prev["raw"])
                dt = (now - datetime.fromisoformat(prev["collected_at"])).total_seconds()
            restarted = bool(prev_raw and raw.get("uptime_sec") is not None and prev_raw.get("uptime_sec") is not None
                             and raw["uptime_sec"] < prev_raw["uptime_sec"])
            queries = mod.collect_queries(conn)
            qdelta = store_queries(server_id, queries, now, reset=restarted)
            metrics = health.compute_metrics(prev_raw, raw, dt, qdelta)
            with db() as c:
                c.execute("INSERT INTO health_samples(server_id,collected_at,metrics,raw) VALUES(?,?,?,?)",
                          (server_id, iso(now), json.dumps(metrics), json.dumps(raw)))
                c.execute("UPDATE servers SET last_collected_at=?, last_error=NULL, server_version=? WHERE id=?",
                          (iso(now), info.get("version"), server_id))
            need_schema = with_schema
            if need_schema is None:
                with db() as c:
                    last = c.execute("SELECT collected_at FROM schema_snapshots WHERE server_id=? ORDER BY id DESC LIMIT 1",
                                     (server_id,)).fetchone()
                need_schema = not last or datetime.fromisoformat(last["collected_at"]) < now - timedelta(hours=SCHEMA_REFRESH_HOURS)
            if need_schema:
                refresh_schema(server, conn, info)
            from . import extras
            extras.after_collect(server, conn, mod, raw, prev_raw, now)
        health.detect_anomalies(server_id, server["db_type"], now)
        from . import extras
        extras.after_cycle(server, now)
        if server.get("last_error"):
            from .alerts import emit
            emit(server_id, "unreachable", "info", "Server reachable again", "Collection is working again.",
                 dedupe_key="up", repeat_hours=0.05)
        return {"collected_at": iso(now), "query_patterns": len(queries), "metrics": metrics}
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"[:1000]
        with db() as c:
            c.execute("UPDATE servers SET last_error=? WHERE id=?", (msg, server_id))
        if not server.get("last_error"):
            from .alerts import emit
            emit(server_id, "unreachable", "critical", "Server unreachable", f"Collection failed: {msg}",
                 dedupe_key="down", repeat_hours=1)
        raise


def refresh_schema(server, conn=None, info=None):
    if conn is None:
        with connect(server) as conn2:
            raw, info2 = engine_module(server).collect_health(conn2)
            return refresh_schema(server, conn2, info2)
    if server["db_type"] == "mysql":
        with db() as c:
            schemas = [r["schema_name"] for r in c.execute(
                "SELECT DISTINCT schema_name FROM query_stats WHERE server_id=? AND schema_name IS NOT NULL AND schema_name<>''",
                (server["id"],)).fetchall()]
        if server.get("database_name") and server["database_name"] not in schemas:
            schemas.append(server["database_name"])
        data = my.collect_schema(conn, schemas[:25])
    elif server["db_type"] == "sqlserver":
        data = engine_module(server).collect_schema(conn)
    else:
        data = pg.collect_schema(conn)
    data["config"] = (info or {}).get("variables", {})
    data["collected_at"] = iso()
    prev = latest_schema(server["id"])
    try:
        from . import tracking
        tracking.record_snapshot(server["id"], prev, data)
    except Exception:
        import logging
        logging.getLogger("dpa.tracking").exception("schema change tracking failed")
    with db() as c:
        c.execute("INSERT INTO schema_snapshots(server_id,collected_at,data) VALUES(?,?,?)",
                  (server["id"], data["collected_at"], json.dumps(data, default=str)))
        c.execute("DELETE FROM schema_snapshots WHERE server_id=? AND id NOT IN "
                  "(SELECT id FROM schema_snapshots WHERE server_id=? ORDER BY id DESC LIMIT 3)", (server["id"], server["id"]))
    return data


def latest_schema(server_id):
    with db() as c:
        row = c.execute("SELECT data FROM schema_snapshots WHERE server_id=? ORDER BY id DESC LIMIT 1", (server_id,)).fetchone()
    return json.loads(row["data"]) if row else None


def purge_own_queries():
    """Remove the app's own monitoring statements collected by earlier versions (run at start-up).
    Returns the number of query patterns removed."""
    from .collectors.own_queries import is_own_query
    removed = 0
    with db() as c:
        for r in c.execute("SELECT server_id, qkey, query_text FROM query_stats").fetchall():
            if is_own_query(r["query_text"]):
                c.execute("DELETE FROM query_deltas WHERE server_id=? AND qkey=?", (r["server_id"], r["qkey"]))
                c.execute("DELETE FROM query_stats WHERE server_id=? AND qkey=?", (r["server_id"], r["qkey"]))
                removed += 1
        for r in c.execute("SELECT id, query_text FROM workload_snapshots WHERE source='log_import'").fetchall():
            if is_own_query(r["query_text"]):
                c.execute("DELETE FROM workload_snapshots WHERE id=?", (r["id"],))
    return removed


def cleanup(retention_days):
    cutoff = iso(utcnow() - timedelta(days=retention_days))
    with db() as c:
        c.execute("DELETE FROM health_samples WHERE collected_at < ?", (cutoff,))
        c.execute("DELETE FROM query_deltas WHERE collected_at < ?", (cutoff,))
        c.execute("DELETE FROM anomalies WHERE resolved_at IS NOT NULL AND resolved_at < ?", (cutoff,))
        c.execute("DELETE FROM advisor_runs WHERE id NOT IN (SELECT id FROM advisor_runs ORDER BY id DESC LIMIT 200)")
        c.execute("DELETE FROM ai_reports WHERE created_at < ?", (cutoff,))
        c.execute("DELETE FROM cloud_metrics WHERE collected_at < ?", (cutoff,))
        c.execute("DELETE FROM lock_events WHERE last_seen < ?", (cutoff,))
        c.execute("DELETE FROM events WHERE created_at < ?", (cutoff,))
        c.execute("DELETE FROM security_findings WHERE resolved_at IS NOT NULL AND resolved_at < ?", (cutoff,))
        long_cutoff = iso(utcnow() - timedelta(days=max(retention_days, 400)))
        c.execute("DELETE FROM config_changes WHERE detected_at < ?", (long_cutoff,))
        c.execute("DELETE FROM plan_history WHERE captured_at < ?", (long_cutoff,))
        c.execute("DELETE FROM markers WHERE at < ?", (long_cutoff,))
        c.execute("DELETE FROM table_sizes WHERE collected_at < ?", (long_cutoff,))
        c.execute("DELETE FROM schema_changes WHERE detected_at < ?", (long_cutoff,))
