# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Microsoft SQL Server / Azure SQL collectors (pymssql). All queries read dynamic management
views and catalog views; nothing is changed on the server. Needs VIEW SERVER STATE (or VIEW
SERVER PERFORMANCE STATE on SQL Server 2022) and VIEW DATABASE STATE in the monitored database."""
import json
import re
from .connections import fetch_all, fetch_one, try_fetch
from .own_queries import is_own_query

_STMT = """SUBSTRING(st.text, (qs.statement_start_offset / 2) + 1,
          ((CASE qs.statement_end_offset WHEN -1 THEN DATALENGTH(st.text) ELSE qs.statement_end_offset END
            - qs.statement_start_offset) / 2) + 1)"""

_QUERY_SQL = f"""
SELECT TOP 1000 CONVERT(varchar(20), qs.query_hash, 1) AS digest,
       SUM(qs.execution_count) AS calls, SUM(qs.total_elapsed_time) / 1000.0 AS total_ms,
       SUM(qs.total_worker_time) / 1000.0 AS cpu_ms, SUM(qs.total_logical_reads) AS logical_reads,
       SUM(qs.total_physical_reads) AS physical_reads, SUM(qs.total_rows) AS rows_returned,
       COUNT(DISTINCT qs.query_plan_hash) AS plans, MIN(qs.creation_time) AS first_seen,
       MAX(qs.last_execution_time) AS last_seen, MAX({_STMT}) AS sample, MAX(DB_NAME(st.dbid)) AS dbname
FROM sys.dm_exec_query_stats qs CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
WHERE qs.query_hash <> 0x0000000000000000
GROUP BY qs.query_hash
ORDER BY SUM(qs.total_elapsed_time) DESC
"""

_STR = re.compile(r"N?'(?:[^']|'')*'")
_NUM = re.compile(r"(?<![\w@#$.])-?\d+(?:\.\d+)?\b")


def normalize_literals(sql):
    """SQL Server keeps literal values in cached statements; replace them so only the query's
    shape is stored as its text (the original stays as the sample, which is never sent to AI)."""
    s = _STR.sub("?", sql or "")
    s = re.sub(r"(?<![\w@#$])0x[0-9A-Fa-f]+\b", "?", s)
    s = _NUM.sub("?", s)
    s = re.sub(r"\(\s*\?\s*(?:,\s*\?\s*)+\)", "(?)", s)
    return re.sub(r"\s+", " ", s).strip()


def collect_queries(conn):
    rows = fetch_all(conn, _QUERY_SQL)
    out = []
    for r in rows:
        sample = (r["sample"] or "").strip()
        if not sample or is_own_query(sample):
            continue
        out.append({
            "qkey": r["digest"], "digest": r["digest"], "schema_name": None,  # names resolve against dbo
            "query_text": normalize_literals(sample)[:20000], "sample_text": sample[:20000],
            "first_seen": str(r["first_seen"] or ""), "last_seen": str(r["last_seen"] or ""),
            "calls": float(r["calls"] or 0), "total_ms": float(r["total_ms"] or 0), "lock_ms": None,
            "rows_examined": None, "rows_returned": float(r["rows_returned"] or 0), "rows_affected": None,
            "no_index_used": None, "no_good_index_used": None, "tmp_disk_tables": None, "select_scan": None, "sort_rows": None,
            "extra": {"cpu_ms": float(r["cpu_ms"] or 0), "logical_reads": float(r["logical_reads"] or 0),
                      "physical_reads": float(r["physical_reads"] or 0), "plans": int(r["plans"] or 0),
                      "database": r["dbname"]},
        })
    return out


CONFIG_VARS = ("max degree of parallelism", "cost threshold for parallelism", "max server memory (MB)",
               "min server memory (MB)", "optimize for ad hoc workloads", "max worker threads", "user connections",
               "backup compression default", "fill factor (%)", "remote admin connections", "blocked process threshold (s)")

_COUNTERS = {
    "Batch Requests/sec": "ops", "SQL Compilations/sec": "compilations", "Full Scans/sec": "full_scans",
    "Page lookups/sec": "cache_requests", "Page reads/sec": "cache_reads", "Page writes/sec": "page_writes",
    "Number of Deadlocks/sec": "deadlocks", "Lock Waits/sec": "lock_waits", "Lock Wait Time (ms)": "lock_wait_ms",
    "Lock Timeouts (timeout > 0)/sec": "lock_timeouts", "Workfiles Created/sec": "tmp_disk",
    "Transactions/sec": "commits", "User Connections": "connections", "Page life expectancy": "page_life_expectancy",
    "Memory Grants Pending": "memory_grants_pending",
}


def collect_health(conn):
    names = ",".join("'" + k.replace("'", "''") + "'" for k in _COUNTERS)
    raw = {}
    for r in fetch_all(conn, f"SELECT RTRIM(object_name) AS obj, RTRIM(counter_name) AS name, RTRIM(instance_name) AS inst, "
                             f"cntr_value AS v FROM sys.dm_os_performance_counters WHERE counter_name IN ({names})"):
        key = _COUNTERS.get(r["name"])
        if not key:
            continue
        inst = (r["inst"] or "").strip()
        if key in ("deadlocks", "lock_waits", "lock_wait_ms", "lock_timeouts", "commits") and inst not in ("_Total", ""):
            continue
        if key == "page_life_expectancy" and "Buffer Manager" not in (r["obj"] or ""):
            continue
        if key == "commits" and "Databases" not in (r["obj"] or ""):
            continue
        raw[key] = float(r["v"] or 0)
    req = fetch_one(conn, """
        SELECT COUNT(*) AS active,
               SUM(CASE WHEN blocking_session_id <> 0 THEN 1 ELSE 0 END) AS blocked,
               SUM(CASE WHEN total_elapsed_time >= 30000 THEN 1 ELSE 0 END) AS long_running,
               COALESCE(MAX(total_elapsed_time), 0) / 1000.0 AS longest
        FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
        WHERE s.is_user_process = 1 AND r.session_id <> @@SPID""") or {}
    info = fetch_one(conn, """
        SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)) AS version,
               CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition, @@MAX_CONNECTIONS AS max_connections,
               DATEDIFF(SECOND, (SELECT sqlserver_start_time FROM sys.dm_os_sys_info), SYSDATETIME()) AS uptime_sec,
               (SELECT SUM(CAST(size AS bigint)) * 8192 FROM sys.database_files WHERE type = 0) AS db_size_bytes""") or {}
    raw.update({"active_sessions": float(req.get("active") or 0), "blocked_sessions": float(req.get("blocked") or 0),
                "long_running": float(req.get("long_running") or 0), "longest_query_sec": float(req.get("longest") or 0),
                "max_connections": float(info.get("max_connections") or 0) or None,
                "uptime_sec": float(info.get("uptime_sec") or 0), "db_size_bytes": float(info.get("db_size_bytes") or 0)})
    lag = try_fetch(conn, "SELECT MAX(DATEDIFF(SECOND, last_commit_time, GETDATE())) AS lag FROM sys.dm_hadr_database_replica_states "
                          "WHERE is_local = 1 AND is_primary_replica = 0 AND database_id = DB_ID()", default=None)
    if lag and lag[0]["lag"] is not None:
        raw["replication_lag_sec"] = float(lag[0]["lag"])
    variables = {r["name"]: str(r["value"]) for r in try_fetch(
        conn, "SELECT name, CAST(value_in_use AS nvarchar(64)) AS value FROM sys.configurations WHERE name IN (" +
              ",".join("'" + v.replace("'", "''") + "'" for v in CONFIG_VARS) + ")", default=[])}
    version = f"{info.get('version') or ''} {info.get('edition') or ''}".strip()
    variables["version"] = version
    return {k: v for k, v in raw.items() if v is not None}, {"variables": variables, "version": version}


def lock_waits(conn):
    return [dict(r) for r in try_fetch(conn, """
        SELECT TOP 100 r.session_id AS waiting_id, LEFT(wt.text, 500) AS waiting_query, r.blocking_session_id AS blocking_id,
               LEFT(bt.text, 500) AS blocking_query, r.wait_time / 1000 AS wait_seconds, r.wait_type, r.wait_resource
        FROM sys.dm_exec_requests r
        OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) wt
        LEFT JOIN sys.dm_exec_connections bc ON bc.session_id = r.blocking_session_id
        OUTER APPLY sys.dm_exec_sql_text(bc.most_recent_sql_handle) bt
        WHERE r.blocking_session_id <> 0""", default=[])]


def live_activity(conn):
    sessions = try_fetch(conn, """
        SELECT TOP 200 s.session_id AS id, s.login_name AS [user], s.host_name AS client, DB_NAME(r.database_id) AS db,
               r.command, r.total_elapsed_time / 1000 AS seconds, r.status AS state, r.wait_type, LEFT(t.text, 2000) AS query
        FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
        OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t
        WHERE s.is_user_process = 1 AND r.session_id <> @@SPID ORDER BY r.total_elapsed_time DESC""", default=[])
    return {"sessions": [dict(s) for s in sessions], "lock_waits": lock_waits(conn)}


def collect_schema(conn, schemas=None):
    tables, by_id = [], {}
    for r in fetch_all(conn, """
            SELECT s.name AS sch, t.name, t.object_id AS oid,
                   SUM(CASE WHEN ps.index_id IN (0, 1) THEN ps.row_count ELSE 0 END) AS rows,
                   SUM(CASE WHEN ps.index_id IN (0, 1) THEN ps.used_page_count ELSE 0 END) * 8192 AS data_bytes,
                   SUM(CASE WHEN ps.index_id > 1 THEN ps.used_page_count ELSE 0 END) * 8192 AS index_bytes,
                   MAX(ps.partition_number) AS partitions
            FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id
            JOIN sys.dm_db_partition_stats ps ON ps.object_id = t.object_id
            WHERE t.is_ms_shipped = 0 GROUP BY s.name, t.name, t.object_id"""):
        t = {"schema": r["sch"], "name": r["name"], "engine": "table", "rows": int(r["rows"] or 0),
             "data_bytes": int(r["data_bytes"] or 0), "index_bytes": int(r["index_bytes"] or 0), "columns": [], "indexes": [],
             "foreign_keys": [], "stats": {}, "partitioned": int(r["partitions"] or 1) > 1}
        tables.append(t)
        by_id[r["oid"]] = t
    cols = {}
    for r in fetch_all(conn, """
            SELECT c.object_id AS oid, c.column_id, c.name, ty.name AS base_type, c.max_length, c.precision, c.scale, c.is_nullable
            FROM sys.columns c JOIN sys.types ty ON ty.user_type_id = c.user_type_id
            JOIN sys.tables t ON t.object_id = c.object_id WHERE t.is_ms_shipped = 0 ORDER BY c.object_id, c.column_id"""):
        t = by_id.get(r["oid"])
        if t is None:
            continue
        typ = r["base_type"]
        if typ in ("varchar", "nvarchar", "char", "nchar", "varbinary", "binary"):
            n = r["max_length"]
            typ += "(max)" if n == -1 else f"({n // 2 if typ.startswith('n') else n})"
        elif typ in ("decimal", "numeric"):
            typ += f"({r['precision']},{r['scale']})"
        t["columns"].append({"name": r["name"], "type": typ, "base_type": r["base_type"].lower(), "nullable": bool(r["is_nullable"]),
                             "ndv": None})
        cols[(r["oid"], r["column_id"])] = r["name"]
    usage = {(r["oid"], r["index_id"]): r for r in try_fetch(conn, """
            SELECT object_id AS oid, index_id, user_seeks + user_scans + user_lookups AS reads, user_updates
            FROM sys.dm_db_index_usage_stats WHERE database_id = DB_ID()""", default=[])}
    sizes = {(r["oid"], r["index_id"]): r["bytes"] for r in try_fetch(conn, """
            SELECT object_id AS oid, index_id, SUM(used_page_count) * 8192 AS bytes FROM sys.dm_db_partition_stats
            GROUP BY object_id, index_id""", default=[])}
    idx = {}
    for r in fetch_all(conn, """
            SELECT i.object_id AS oid, i.index_id, i.name, i.is_unique, i.is_primary_key, i.type_desc, i.has_filter, i.is_disabled,
                   ic.key_ordinal, ic.is_included_column, ic.is_descending_key, ic.column_id
            FROM sys.indexes i JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
            JOIN sys.tables t ON t.object_id = i.object_id
            WHERE t.is_ms_shipped = 0 AND i.type > 0 ORDER BY i.object_id, i.index_id, ic.key_ordinal, ic.index_column_id"""):
        t = by_id.get(r["oid"])
        if t is None:
            continue
        key = (r["oid"], r["index_id"])
        i = idx.get(key)
        if i is None:
            u = usage.get(key)
            i = idx[key] = {"name": r["name"], "columns": [], "include": [], "unique": bool(r["is_unique"]),
                            "primary": bool(r["is_primary_key"]), "partial": bool(r["has_filter"]), "expression": False,
                            "method": (r["type_desc"] or "").lower(), "visible": not r["is_disabled"],
                            "clustered": r["type_desc"] == "CLUSTERED",
                            "scans": float(u["reads"]) if u else 0.0, "writes": float(u["user_updates"]) if u else 0.0,
                            "size_bytes": int(sizes.get(key) or 0)}
            t["indexes"].append(i)
        name = cols.get((r["oid"], r["column_id"]), "?")
        if r["is_included_column"]:
            i["include"].append(name)
        elif r["key_ordinal"]:
            i["columns"].append(name)
    for r in try_fetch(conn, """
            SELECT fk.parent_object_id AS oid, fk.name, fkc.parent_column_id AS col
            FROM sys.foreign_keys fk JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id
            ORDER BY fk.object_id, fkc.constraint_column_id""", default=[]):
        t = by_id.get(r["oid"])
        if t is None:
            continue
        fk = next((f for f in t["foreign_keys"] if f["name"] == r["name"]), None)
        if fk is None:
            fk = {"name": r["name"], "columns": []}
            t["foreign_keys"].append(fk)
        fk["columns"].append(cols.get((r["oid"], r["col"]), "?"))
    for t in tables:
        t["has_pk"] = any(i["primary"] for i in t["indexes"])
        t["stats"]["heap"] = not any(i.get("clustered") for i in t["indexes"])
    info = fetch_one(conn, """
        SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)) AS version, DB_NAME() AS db,
               DATEDIFF(SECOND, (SELECT sqlserver_start_time FROM sys.dm_os_sys_info), SYSDATETIME()) / 86400.0 AS age""") or {}
    return {"engine": "sqlserver", "version": info.get("version"), "stats_age_days": float(info.get("age") or 0),
            "hypopg": None, "schemas": [info.get("db")], "tables": tables, "missing_indexes": missing_indexes(conn)}


def missing_indexes(conn):
    """SQL Server's own missing-index suggestions for the current database."""
    rows = try_fetch(conn, """
        SELECT TOP 50 OBJECT_SCHEMA_NAME(d.object_id, d.database_id) AS sch, OBJECT_NAME(d.object_id, d.database_id) AS tbl,
               d.equality_columns, d.inequality_columns, d.included_columns, gs.user_seeks, gs.user_scans,
               gs.avg_total_user_cost, gs.avg_user_impact, gs.last_user_seek
        FROM sys.dm_db_missing_index_details d
        JOIN sys.dm_db_missing_index_groups g ON g.index_handle = d.index_handle
        JOIN sys.dm_db_missing_index_group_stats gs ON gs.group_handle = g.index_group_handle
        WHERE d.database_id = DB_ID()
        ORDER BY gs.avg_total_user_cost * gs.avg_user_impact * (gs.user_seeks + gs.user_scans) DESC""", default=[])
    split = lambda s: [c.strip().strip("[]") for c in (s or "").split(",") if c.strip()]
    return [{"schema": r["sch"], "table": r["tbl"], "equality": split(r["equality_columns"]),
             "inequality": split(r["inequality_columns"]), "include": split(r["included_columns"]),
             "seeks": float(r["user_seeks"] or 0) + float(r["user_scans"] or 0), "avg_cost": float(r["avg_total_user_cost"] or 0),
             "impact_pct": float(r["avg_user_impact"] or 0), "last_seek": str(r["last_user_seek"] or "")} for r in rows]


def full_settings(conn):
    out = {r["name"]: str(r["value"]) for r in fetch_all(
        conn, "SELECT name, CAST(value_in_use AS nvarchar(64)) AS value FROM sys.configurations")}
    for r in try_fetch(conn, "SELECT name, CAST(value AS nvarchar(256)) AS value FROM sys.database_scoped_configurations", default=[]):
        out[f"db:{r['name']}"] = str(r["value"])
    db = try_fetch(conn, """
        SELECT compatibility_level, is_read_committed_snapshot_on, snapshot_isolation_state_desc, is_auto_create_stats_on,
               is_auto_update_stats_on, is_auto_update_stats_async_on, recovery_model_desc, page_verify_option_desc,
               is_query_store_on, is_auto_shrink_on, is_auto_close_on
        FROM sys.databases WHERE database_id = DB_ID()""", default=[])
    if db:
        out.update({f"db:{k}": str(v) for k, v in db[0].items()})
    return out


def replication_status(conn):
    """Always On availability groups (the database being monitored)."""
    out = {"role": "standalone", "channels": [], "replicas": []}
    rows = try_fetch(conn, """
        SELECT ag.name AS ag, ar.replica_server_name AS replica, ars.is_local, ars.role_desc, ars.connected_state_desc,
               ars.synchronization_health_desc, drs.synchronization_state_desc, drs.log_send_queue_size, drs.redo_queue_size,
               DATEDIFF(SECOND, drs.last_commit_time, GETDATE()) AS lag_sec
        FROM sys.dm_hadr_availability_replica_states ars
        JOIN sys.availability_replicas ar ON ar.replica_id = ars.replica_id
        JOIN sys.availability_groups ag ON ag.group_id = ars.group_id
        LEFT JOIN sys.dm_hadr_database_replica_states drs ON drs.replica_id = ars.replica_id AND drs.database_id = DB_ID()""",
                     default=[])
    local = next((r for r in rows if r["is_local"]), None)
    if not local:
        return out
    if local["role_desc"] == "PRIMARY":
        out["role"] = "source"
        out["replicas"] = [{"client": r["replica"], "state": r["connected_state_desc"], "sync_state": r["synchronization_state_desc"],
                            "health": r["synchronization_health_desc"], "lag_sec": float(r["lag_sec"]) if r["lag_sec"] is not None else None,
                            "lag_bytes": float(r["log_send_queue_size"] or 0) * 1024} for r in rows if not r["is_local"]]
        for r in rows:
            if not r["is_local"] and r["connected_state_desc"] != "CONNECTED":
                out["replicas"] = [x for x in out["replicas"] if x["client"] != r["replica"]]  # counts as disconnected
    else:
        out["role"] = "replica"
        out["channels"].append({"channel": local["ag"], "source": next((r["replica"] for r in rows if r["role_desc"] == "PRIMARY"), "?"),
                                "io_running": "Yes" if local["connected_state_desc"] == "CONNECTED" else "No",
                                "sql_running": "Yes" if local["synchronization_health_desc"] == "HEALTHY" else local["synchronization_health_desc"],
                                "state": local["synchronization_state_desc"],
                                "lag_sec": float(local["lag_sec"]) if local["lag_sec"] is not None else None,
                                "last_io_error": None, "last_sql_error": None})
    return out


def check_deadlocks(server_id, conn):
    """Deadlock graphs kept by the built-in system_health Extended Events session."""
    from ..locks import parse_mssql_deadlock_xml, record_deadlock
    from ..storage import get_state, set_state
    rows = try_fetch(conn, """
        SELECT TOP 20 CONVERT(varchar(30), x.ev.value('@timestamp', 'datetime2'), 126) AS ts,
               CAST(x.ev.query('(data/value/deadlock)[1]') AS nvarchar(max)) AS graph
        FROM (SELECT CAST(t.target_data AS xml) AS td FROM sys.dm_xe_session_targets t
              JOIN sys.dm_xe_sessions s ON s.address = t.event_session_address
              WHERE s.name = 'system_health' AND t.target_name = 'ring_buffer') AS d
        CROSS APPLY d.td.nodes('RingBufferTarget/event[@name="xml_deadlock_report"]') AS x(ev)
        ORDER BY ts DESC""", default=None)
    if rows is None:
        return None
    latest = max((r["ts"] for r in rows), default="")
    seen = get_state(server_id, "mssql_deadlock_ts")
    set_state(server_id, "mssql_deadlock_ts", max(latest, seen or ""))
    if seen is None:
        return 0  # first look: older deadlocks are history, not news
    n = 0
    for r in sorted(rows, key=lambda r: r["ts"]):
        if r["ts"] <= seen:
            continue
        try:
            g = parse_mssql_deadlock_xml(r["graph"]) or {"processes": []}
        except Exception:
            g = {"processes": []}
        victim = next((p for p in g["processes"] if p["victim"]), None)
        other = next((p for p in g["processes"] if not p["victim"]), None)
        if record_deadlock(server_id, f"xe:{r['ts']}", r["ts"] + "+00:00", (victim or {}).get("query"), (other or {}).get("query"),
                           {"server_time": r["ts"], "processes": g["processes"], "raw": (r["graph"] or "")[:20000]}):
            n += 1
    return n


def _relop(el, ns):
    node = {"PhysicalOp": el.get("PhysicalOp"), "LogicalOp": el.get("LogicalOp"),
            "EstimateRows": el.get("EstimateRows"), "EstimatedTotalSubtreeCost": el.get("EstimatedTotalSubtreeCost")}
    obj = None
    for child in el:
        if child.tag.endswith("}RelOp"):
            continue
        obj = child.find(f".//{ns}Object")
        if obj is not None:
            break
    if obj is not None:
        node["Table"] = f"{obj.get('Schema', '')}.{obj.get('Table', '')}".replace("[", "").replace("]", "")
        if obj.get("Index"):
            node["Index"] = obj.get("Index").strip("[]")
    kids = [_relop(k, ns) for k in el.iter(f"{ns}RelOp") if k is not el and _parent_relop(el, k, ns)]
    if kids:
        node["Plans"] = kids
    return node


def _parent_relop(root, target, ns):
    """True when `target` is a direct RelOp child of `root` (no RelOp in between)."""
    stack = [(c, False) for c in root]
    while stack:
        el, under = stack.pop()
        if el is target:
            return not under
        is_rel = el.tag == f"{ns}RelOp"
        stack.extend((c, under or is_rel) for c in el)
    return False


def explain(conn, sql):
    """Estimated plan (SET SHOWPLAN_XML ON: the statement is compiled, never run)."""
    import xml.etree.ElementTree as ET
    with conn.cursor() as cur:
        cur.execute("SET SHOWPLAN_XML ON")
        try:
            cur.execute(sql)
            row = cur.fetchone()
        finally:
            cur.execute("SET SHOWPLAN_XML OFF")
    xml_text = list(row.values())[0] if isinstance(row, dict) else row[0]
    root = ET.fromstring(xml_text)
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    first = root.find(f".//{ns}RelOp")
    return _relop(first, ns) if first is not None else {}


def setup_sql(user="dpa_monitor"):
    return (f"CREATE LOGIN {user} WITH PASSWORD = 'choose-a-strong-password';\n"
            f"GRANT VIEW SERVER STATE TO {user};  -- SQL Server 2022+: VIEW SERVER PERFORMANCE STATE\n"
            f"GRANT VIEW ANY DEFINITION TO {user};\n"
            f"USE your_app_db;\n"
            f"CREATE USER {user} FOR LOGIN {user};\n"
            f"GRANT VIEW DATABASE STATE TO {user};\n"
            f"GRANT SHOWPLAN TO {user};  -- optional: estimated plans for plan-change tracking")


def dumps(obj):
    return json.dumps(obj, default=str)
