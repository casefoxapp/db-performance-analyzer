# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""MySQL / MariaDB collectors. All queries are read-only."""
import pymysql
from .connections import fetch_all, try_fetch
from .own_queries import is_own_query

PS_TO_MS = 1_000_000_000  # performance_schema timers are in picoseconds
SYSTEM_SCHEMAS = ("performance_schema", "mysql", "sys", "information_schema")

_DIGEST_COLS = ("SCHEMA_NAME, DIGEST, DIGEST_TEXT, COUNT_STAR, SUM_TIMER_WAIT, SUM_LOCK_TIME, SUM_ROWS_EXAMINED, "
                "SUM_ROWS_SENT, SUM_ROWS_AFFECTED, SUM_CREATED_TMP_DISK_TABLES, SUM_SELECT_SCAN, SUM_SORT_ROWS, "
                "SUM_NO_INDEX_USED, SUM_NO_GOOD_INDEX_USED, FIRST_SEEN, LAST_SEEN")
_DIGEST_FROM = (" FROM performance_schema.events_statements_summary_by_digest WHERE DIGEST IS NOT NULL "
                "AND (SCHEMA_NAME IS NULL OR SCHEMA_NAME NOT IN ('performance_schema','mysql','sys','information_schema')) "
                "ORDER BY SUM_TIMER_WAIT DESC LIMIT 1000")


def collect_queries(conn):
    """Cumulative per-digest statistics. QUERY_SAMPLE_TEXT (8.0.14+) gives a real example
    statement that EXPLAIN can run against."""
    try:
        rows = fetch_all(conn, "SELECT " + _DIGEST_COLS + ", QUERY_SAMPLE_TEXT" + _DIGEST_FROM)
    except pymysql.err.OperationalError:
        rows = fetch_all(conn, "SELECT " + _DIGEST_COLS + _DIGEST_FROM)
    out = []
    for r in rows:
        if is_own_query(r["DIGEST_TEXT"]):
            continue  # this app's own monitoring statements
        schema = r.get("SCHEMA_NAME")
        out.append({
            "qkey": f"{schema or ''}:{r['DIGEST']}",
            "digest": r["DIGEST"],
            "schema_name": schema,
            "query_text": r["DIGEST_TEXT"],
            "sample_text": r.get("QUERY_SAMPLE_TEXT"),
            "first_seen": str(r.get("FIRST_SEEN") or ""),
            "last_seen": str(r.get("LAST_SEEN") or ""),
            "calls": float(r["COUNT_STAR"] or 0),
            "total_ms": float(r["SUM_TIMER_WAIT"] or 0) / PS_TO_MS,
            "lock_ms": float(r["SUM_LOCK_TIME"] or 0) / PS_TO_MS,
            "rows_examined": float(r["SUM_ROWS_EXAMINED"] or 0),
            "rows_returned": float(r["SUM_ROWS_SENT"] or 0),
            "rows_affected": float(r["SUM_ROWS_AFFECTED"] or 0),
            "no_index_used": float(r["SUM_NO_INDEX_USED"] or 0),
            "no_good_index_used": float(r["SUM_NO_GOOD_INDEX_USED"] or 0),
            "tmp_disk_tables": float(r["SUM_CREATED_TMP_DISK_TABLES"] or 0),
            "select_scan": float(r["SUM_SELECT_SCAN"] or 0),
            "sort_rows": float(r["SUM_SORT_ROWS"] or 0),
        })
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


CONFIG_VARS = ("version", "version_comment", "max_connections", "innodb_buffer_pool_size", "innodb_lock_wait_timeout",
               "innodb_log_file_size", "innodb_redo_log_capacity", "innodb_flush_log_at_trx_commit", "tmp_table_size",
               "max_heap_table_size", "sort_buffer_size", "join_buffer_size", "table_open_cache", "thread_cache_size",
               "long_query_time", "slow_query_log", "performance_schema", "innodb_io_capacity",
               "transaction_isolation", "max_execution_time", "innodb_deadlock_detect", "read_only",
               "performance_schema_max_digest_length", "innodb_flush_method", "sync_binlog", "innodb_buffer_pool_instances")


def collect_health(conn):
    """Raw counters (cumulative) and gauges (point in time). Rates are worked out later from
    two samples, see health.py."""
    status = {r["Variable_name"]: r["Value"] for r in fetch_all(conn, "SHOW GLOBAL STATUS")}
    variables = {r["Variable_name"]: r["Value"] for r in fetch_all(
        conn, "SHOW GLOBAL VARIABLES WHERE Variable_name IN (" + ",".join("'" + v + "'" for v in CONFIG_VARS) + ")")}
    g = lambda k: _num(status.get(k)) or 0.0
    raw = {
        "ops": g("Questions"),
        "rows_read": g("Innodb_rows_read"),
        "rows_written": g("Innodb_rows_inserted") + g("Innodb_rows_updated") + g("Innodb_rows_deleted"),
        "cache_reads": g("Innodb_buffer_pool_reads"),
        "cache_requests": g("Innodb_buffer_pool_read_requests"),
        "tmp_disk": g("Created_tmp_disk_tables"),
        "slow_queries": g("Slow_queries"),
        "lock_waits": g("Innodb_row_lock_waits"),
        "lock_wait_ms": g("Innodb_row_lock_time"),
        "commits": g("Com_commit"),
        "rollbacks": g("Com_rollback"),
        "aborted_connects": g("Aborted_connects"),
        "bytes_in": g("Bytes_received"),
        "bytes_out": g("Bytes_sent"),
        "full_scans": g("Select_scan"),
        "tmp_tables": g("Created_tmp_tables"),
        "connections_total": g("Connections"),
        "threads_created": g("Threads_created"),
        "max_used_connections": g("Max_used_connections"),
        "sort_merge_passes": g("Sort_merge_passes"),
        "opened_tables": g("Opened_tables"),
        "table_open_cache_overflows": g("Table_open_cache_overflows"),
        "uptime_sec": g("Uptime"),
        "connections": g("Threads_connected"),
        "max_connections": _num(variables.get("max_connections")),
        "active_sessions": max(g("Threads_running") - 1, 0),  # minus this monitoring session
    }
    errs = try_fetch(conn, "SELECT ERROR_NAME, SUM_ERROR_RAISED FROM performance_schema.events_errors_summary_global_by_error "
                           "WHERE ERROR_NAME IN ('ER_LOCK_WAIT_TIMEOUT','ER_LOCK_DEADLOCK')", default=None)
    if errs is not None:
        e = {r["ERROR_NAME"]: _num(r["SUM_ERROR_RAISED"]) or 0 for r in errs}
        raw["lock_timeouts"] = e.get("ER_LOCK_WAIT_TIMEOUT", 0.0)
        raw["deadlocks"] = e.get("ER_LOCK_DEADLOCK", 0.0)
    rows = try_fetch(conn, "SELECT COUNT(*) AS n FROM performance_schema.data_lock_waits")
    if rows:
        raw["blocked_sessions"] = float(rows[0]["n"])
    rows = try_fetch(conn, "SELECT COUNT(*) AS n, COALESCE(MAX(TIME),0) AS longest FROM information_schema.PROCESSLIST "
                           "WHERE COMMAND NOT IN ('Sleep','Daemon','Binlog Dump','Binlog Dump GTID') AND TIME >= 30 "
                           "AND ID <> CONNECTION_ID()")
    if rows:
        raw["long_running"] = float(rows[0]["n"])
        raw["longest_query_sec"] = float(rows[0]["longest"])
    for sql, key in (("SHOW REPLICA STATUS", "Seconds_Behind_Source"), ("SHOW SLAVE STATUS", "Seconds_Behind_Master")):
        rows = try_fetch(conn, sql)
        if rows is not None:
            if rows:
                raw["replication_lag_sec"] = _num(rows[0].get(key))
            break
    return raw, {"variables": variables, "version": variables.get("version")}


def live_activity(conn):
    sessions = try_fetch(conn, "SELECT ID AS id, USER AS user, HOST AS client, DB AS db, COMMAND AS command, TIME AS seconds, "
                               "STATE AS state, LEFT(INFO, 2000) AS query FROM information_schema.PROCESSLIST "
                               "WHERE COMMAND NOT IN ('Sleep','Daemon') AND ID <> CONNECTION_ID() ORDER BY TIME DESC LIMIT 200",
                         default=[])
    return {"sessions": [dict(s) for s in sessions], "lock_waits": lock_waits(conn)}


def lock_waits(conn):
    waits = try_fetch(conn, "SELECT r.trx_mysql_thread_id AS waiting_id, LEFT(r.trx_query,500) AS waiting_query, "
                            "b.trx_mysql_thread_id AS blocking_id, LEFT(b.trx_query,500) AS blocking_query, "
                            "TIMESTAMPDIFF(SECOND, r.trx_wait_started, NOW()) AS wait_seconds "
                            "FROM performance_schema.data_lock_waits w "
                            "JOIN information_schema.INNODB_TRX r ON r.trx_id = w.REQUESTING_ENGINE_TRANSACTION_ID "
                            "JOIN information_schema.INNODB_TRX b ON b.trx_id = w.BLOCKING_ENGINE_TRANSACTION_ID LIMIT 100",
                      default=[])
    return [dict(w) for w in waits]


def replication_status(conn):
    """This server as a replica (one entry per channel) and as a source (connected replicas)."""
    out = {"role": "standalone", "channels": [], "replicas": []}
    rows = try_fetch(conn, "SHOW REPLICA STATUS")
    if rows is None:
        rows = try_fetch(conn, "SHOW SLAVE STATUS")
    for r in rows or []:
        g = lambda *keys: next((r.get(k) for k in keys if r.get(k) not in (None, "")), None)
        out["channels"].append({
            "channel": r.get("Channel_Name") or "",
            "source": f"{g('Source_Host', 'Master_Host')}:{g('Source_Port', 'Master_Port')}",
            "io_running": g("Replica_IO_Running", "Slave_IO_Running"),
            "sql_running": g("Replica_SQL_Running", "Slave_SQL_Running"),
            "lag_sec": _num(g("Seconds_Behind_Source", "Seconds_Behind_Master")),
            "last_io_error": g("Last_IO_Error"), "last_sql_error": g("Last_SQL_Error"),
            "state": g("Replica_SQL_Running_State", "Slave_SQL_Running_State"),
            "retrieved_gtid": (g("Retrieved_Gtid_Set") or "")[:300], "executed_gtid": (g("Executed_Gtid_Set") or "")[:300],
        })
    dumps = try_fetch(conn, "SELECT HOST AS host, TIME AS seconds, STATE AS state FROM information_schema.PROCESSLIST "
                            "WHERE COMMAND IN ('Binlog Dump','Binlog Dump GTID')", default=[])
    out["replicas"] = [{"client": d["host"], "state": d["state"], "connected_sec": _num(d["seconds"])} for d in dumps]
    if out["channels"]:
        out["role"] = "replica" if not out["replicas"] else "source+replica"
    elif out["replicas"]:
        out["role"] = "source"
    return out


def full_settings(conn):
    return {r["Variable_name"]: str(r["Value"]) for r in fetch_all(conn, "SHOW GLOBAL VARIABLES")}


def collect_schema(conn, schemas):
    """Tables, columns, indexes and index usage for the given schemas."""
    if not schemas:
        schemas = [r["SCHEMA_NAME"] for r in fetch_all(
            conn, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN "
                  "('performance_schema','mysql','sys','information_schema') LIMIT 25")]
    if not schemas:
        return {"tables": []}
    ph = ",".join(["%s"] * len(schemas))
    tables = {}
    for r in fetch_all(conn, f"SELECT TABLE_SCHEMA, TABLE_NAME, ENGINE, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, DATA_FREE "
                             f"FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' AND TABLE_SCHEMA IN ({ph}) "
                             f"LIMIT 5000", schemas):
        tables[(r["TABLE_SCHEMA"], r["TABLE_NAME"])] = {
            "schema": r["TABLE_SCHEMA"], "name": r["TABLE_NAME"], "engine": r["ENGINE"],
            "rows": int(r["TABLE_ROWS"] or 0), "data_bytes": int(r["DATA_LENGTH"] or 0),
            "index_bytes": int(r["INDEX_LENGTH"] or 0), "columns": [], "indexes": [],
            "stats": {"data_free": int(r["DATA_FREE"] or 0)}}
    for r in fetch_all(conn, f"SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, IS_NULLABLE "
                             f"FROM information_schema.COLUMNS WHERE TABLE_SCHEMA IN ({ph}) "
                             f"ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION", schemas):
        t = tables.get((r["TABLE_SCHEMA"], r["TABLE_NAME"]))
        if t is not None:
            t["columns"].append({"name": r["COLUMN_NAME"], "type": r["COLUMN_TYPE"], "base_type": r["DATA_TYPE"].lower(),
                                 "nullable": r["IS_NULLABLE"] == "YES", "ndv": None})
    stat_sql = ("SELECT TABLE_SCHEMA, TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, CARDINALITY, "
                "SUB_PART, INDEX_TYPE{extra} FROM information_schema.STATISTICS WHERE TABLE_SCHEMA IN ({ph}) "
                "ORDER BY TABLE_SCHEMA, TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX")
    try:
        stats = fetch_all(conn, stat_sql.format(extra=", EXPRESSION, IS_VISIBLE", ph=ph), schemas)
    except pymysql.err.OperationalError:
        stats = fetch_all(conn, stat_sql.format(extra="", ph=ph), schemas)
    idx = {}
    for r in stats:
        key = (r["TABLE_SCHEMA"], r["TABLE_NAME"], r["INDEX_NAME"])
        t = tables.get(key[:2])
        if t is None:
            continue
        i = idx.get(key)
        if i is None:
            i = idx[key] = {"name": r["INDEX_NAME"], "columns": [], "include": [], "unique": not r["NON_UNIQUE"],
                            "primary": r["INDEX_NAME"] == "PRIMARY", "partial": False, "expression": False,
                            "method": (r["INDEX_TYPE"] or "BTREE").lower(), "visible": r.get("IS_VISIBLE", "YES") != "NO",
                            "scans": None, "size_bytes": None}
            t["indexes"].append(i)
        if r["COLUMN_NAME"] is None:
            i["expression"] = True
            i["columns"].append(f"({r.get('EXPRESSION') or 'expr'})")
        else:
            i["columns"].append(r["COLUMN_NAME"] + (f"({r['SUB_PART']})" if r["SUB_PART"] else ""))
        if r["SEQ_IN_INDEX"] == 1 and r["COLUMN_NAME"] and r["CARDINALITY"] is not None:
            for c in t["columns"]:
                if c["name"] == r["COLUMN_NAME"] and (c["ndv"] or 0) < r["CARDINALITY"]:
                    c["ndv"] = float(r["CARDINALITY"])
    for t in tables.values():
        t["has_pk"] = any(i["primary"] for i in t["indexes"])
    for r in try_fetch(conn, f"SELECT TABLE_SCHEMA, TABLE_NAME, COUNT(*) AS n FROM information_schema.PARTITIONS "
                             f"WHERE PARTITION_NAME IS NOT NULL AND TABLE_SCHEMA IN ({ph}) GROUP BY TABLE_SCHEMA, TABLE_NAME",
                       schemas, default=[]):
        t = tables.get((r["TABLE_SCHEMA"], r["TABLE_NAME"]))
        if t is not None:
            t["partitioned"] = int(r["n"])
    usage = try_fetch(conn, f"SELECT OBJECT_SCHEMA, OBJECT_NAME, INDEX_NAME, COUNT_READ, COUNT_FETCH, COUNT_WRITE "
                            f"FROM performance_schema.table_io_waits_summary_by_index_usage WHERE OBJECT_SCHEMA IN ({ph})",
                      schemas, default=[])
    for r in usage:
        t = tables.get((r["OBJECT_SCHEMA"], r["OBJECT_NAME"]))
        if t is None:
            continue
        if r["INDEX_NAME"] is None:  # rows read without any index = full scans
            t["stats"]["full_scan_rows_read"] = float(r["COUNT_READ"] or 0)
            t["stats"]["writes"] = float(r["COUNT_WRITE"] or 0)
        else:
            for i in t["indexes"]:
                if i["name"] == r["INDEX_NAME"]:
                    i["scans"] = float(r["COUNT_FETCH"] or 0)
    uptime = try_fetch(conn, "SHOW GLOBAL STATUS LIKE 'Uptime'", default=[])
    stats_age_days = float(uptime[0]["Value"]) / 86400 if uptime else None
    version = try_fetch(conn, "SELECT VERSION() AS v", default=[{"v": None}])[0]["v"]
    return {"engine": "mysql", "version": version, "stats_age_days": stats_age_days, "hypopg": None,
            "schemas": list(schemas), "tables": list(tables.values())}


def explain(conn, sql, schema=None):
    """EXPLAIN FORMAT=JSON for a SELECT. EXPLAIN plans without running the statement."""
    if schema:
        conn.select_db(schema)
    with conn.cursor() as cur:
        cur.execute("EXPLAIN FORMAT=JSON " + sql)
        row = cur.fetchone()
    import json
    return json.loads(list(row.values())[0])


def collect_mysql(host, port, username, password, database_name=None):
    """Kept for compatibility with v0.1 callers."""
    conn = pymysql.connect(host=host, port=port, user=username, password=password, database=database_name,
                           connect_timeout=8, read_timeout=15, cursorclass=pymysql.cursors.DictCursor)
    try:
        return collect_queries(conn)
    finally:
        conn.close()
