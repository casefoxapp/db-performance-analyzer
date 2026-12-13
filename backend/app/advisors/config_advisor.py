# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Configuration advisor: compares server settings with what the server has actually been doing
(counters over the last day) and the size of the data, and explains each suggested change with
the statement to apply it. The app only suggests; it never changes settings."""
import json
import re
from datetime import timedelta
from ..storage import db, iso, utcnow

_UNITS = {"": 1, "b": 1, "k": 1024, "kb": 1024, "m": 1024 ** 2, "mb": 1024 ** 2, "g": 1024 ** 3, "gb": 1024 ** 3,
          "t": 1024 ** 4, "tb": 1024 ** 4}


def parse_bytes(v):
    """'128MB', '8kB', '4G', '134217728' -> bytes."""
    if v is None:
        return None
    m = re.match(r"^\s*([0-9.]+)\s*([a-zA-Z]*)\s*$", str(v))
    if not m:
        return None
    unit = m.group(2).lower()
    if unit not in _UNITS:
        return None
    return float(m.group(1)) * _UNITS[unit]


def parse_ms(v):
    """'5min', '30s', '1h', '200ms', '0' -> milliseconds (PostgreSQL time settings)."""
    if v is None:
        return None
    m = re.match(r"^\s*(-?[0-9.]+)\s*([a-z]*)\s*$", str(v).lower())
    if not m:
        return None
    mult = {"": 1, "ms": 1, "s": 1000, "min": 60000, "h": 3600000, "d": 86400000}.get(m.group(2))
    return float(m.group(1)) * mult if mult is not None else None


def human(b, engine):
    """Bytes -> '256M' (MySQL option file) or '256MB' (PostgreSQL)."""
    suffix = "" if engine == "mysql" else "B"
    for unit, size in (("G", 1024 ** 3), ("M", 1024 ** 2)):
        if b >= size and b % size == 0 or b >= 10 * size:
            return f"{int(round(b / size))}{unit}{suffix}"
    return f"{int(round(b / 1024))}K{suffix}" if engine == "mysql" else f"{int(round(b / 1024))}kB"


def _round_up(b, step=128 * 1024 ** 2):
    return int(-(-b // step) * step)


def window_counters(server_id, hours=24):
    """Counter increases over the last `hours` from stored raw samples (skips server restarts),
    plus averages of gauges and the latest raw sample."""
    since = iso(utcnow() - timedelta(hours=hours))
    with db() as c:
        rows = c.execute("SELECT collected_at, metrics, raw FROM health_samples WHERE server_id=? AND collected_at>=? "
                         "ORDER BY id", (server_id, since)).fetchall()
    deltas, prev, msum, mcount, latest = {}, None, {}, {}, None
    for r in rows:
        raw = json.loads(r["raw"])
        latest = raw
        if prev is not None and not (raw.get("uptime_sec") is not None and prev.get("uptime_sec") is not None
                                     and raw["uptime_sec"] < prev["uptime_sec"]):
            for k, v in raw.items():
                if isinstance(v, (int, float)) and isinstance(prev.get(k), (int, float)) and v >= prev[k]:
                    deltas[k] = deltas.get(k, 0) + (v - prev[k])
        prev = raw
        for k, v in json.loads(r["metrics"]).items():
            if isinstance(v, (int, float)):
                msum[k] = msum.get(k, 0) + v
                mcount[k] = mcount.get(k, 0) + 1
    avg = {k: msum[k] / mcount[k] for k in msum}
    return {"samples": len(rows), "deltas": deltas, "avg": avg, "latest": latest or {}}


def _f(key, severity, title, reason, current, recommended=None, sql=None, config=None, restart=False, evidence=None):
    return {"key": key, "severity": severity, "title": title, "reason": reason, "current": current,
            "recommended": recommended, "sql": sql, "config_line": config, "restart": restart, "evidence": evidence}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def mysql_findings(v, w, data_bytes):
    out, d, avg, latest = [], w["deltas"], w["avg"], w["latest"]

    def set_mysql(name, value, restart=False):
        sql = None if restart else f"SET PERSIST {name} = {value};"
        cfg = f"[mysqld]\n{name} = {human(value, 'mysql') if isinstance(value, int) and value >= 1024 * 1024 else value}"
        return sql, cfg

    bp = _num(v.get("innodb_buffer_pool_size"))
    hit = avg.get("cache_hit_pct")
    if bp and data_bytes and hit is not None and hit < 99 and bp < data_bytes:
        rec = _round_up(min(data_bytes * 1.1, max(bp * 2, data_bytes * 0.6)))
        sql, cfg = set_mysql("innodb_buffer_pool_size", rec)
        out.append(_f("innodb_buffer_pool_size", "critical" if hit < 95 else "warning", "Buffer pool is smaller than the working data",
                      f"Over the last day {100 - hit:.1f}% of page reads went to disk (cache hit {hit:.1f}%). The analyzed "
                      f"schemas hold {data_bytes / 1024 ** 3:.1f} GB of data and indexes; the buffer pool is "
                      f"{bp / 1024 ** 3:.1f} GB. Keep it under about 70% of the server's RAM.",
                      human(int(bp), "mysql"), human(rec, "mysql"), sql, cfg,
                      evidence={"cache_hit_pct": hit, "data_bytes": data_bytes}))
    tmp, tmp_disk = d.get("tmp_tables"), d.get("tmp_disk")
    if tmp and tmp_disk is not None and tmp >= 100 and tmp_disk / tmp >= 0.25:
        cur = min(_num(v.get("tmp_table_size")) or 0, _num(v.get("max_heap_table_size")) or 0)
        rec = int(max(cur * 2, 64 * 1024 ** 2))
        out.append(_f("tmp_table_size", "warning", "Many temporary tables spill to disk",
                      f"{tmp_disk / tmp * 100:.0f}% of {int(tmp):,} internal temporary tables in the last day went to disk. "
                      f"The in-memory limit is the smaller of tmp_table_size and max_heap_table_size, so raise both. "
                      f"Also check the top queries for GROUP BY / ORDER BY / DISTINCT on unindexed columns.",
                      human(int(cur), "mysql"), human(rec, "mysql"),
                      f"SET PERSIST tmp_table_size = {rec};\nSET PERSIST max_heap_table_size = {rec};",
                      f"[mysqld]\ntmp_table_size = {human(rec, 'mysql')}\nmax_heap_table_size = {human(rec, 'mysql')}"))
    mc, mu = _num(v.get("max_connections")), latest.get("max_used_connections")
    if mc and mu and mu / mc >= 0.85:
        rec = int(mc * 1.5)
        sql, cfg = set_mysql("max_connections", rec)
        out.append(_f("max_connections", "critical" if mu >= mc else "warning", "Connection limit nearly reached",
                      f"Peak use since the last restart was {int(mu)} of {int(mc)} connections. Raise the limit, or better, "
                      f"use a connection pool in the application so idle connections don't pile up.",
                      str(int(mc)), str(rec), sql, cfg))
    created, conns = d.get("threads_created"), d.get("connections_total")
    if conns and conns >= 1000 and created / conns >= 0.1:
        cur = _num(v.get("thread_cache_size")) or 0
        rec = int(max(cur * 2, 64))
        sql, cfg = set_mysql("thread_cache_size", rec)
        out.append(_f("thread_cache_size", "info", "Threads are created for many new connections",
                      f"{created / conns * 100:.0f}% of {int(conns):,} new connections in the last day needed a new thread.",
                      str(int(cur)), str(rec), sql, cfg))
    if (d.get("table_open_cache_overflows") or 0) > 100:
        cur = _num(v.get("table_open_cache")) or 0
        rec = int(max(cur * 2, 4000))
        sql, cfg = set_mysql("table_open_cache", rec)
        out.append(_f("table_open_cache", "info", "Table cache overflows",
                      f"The table cache overflowed {int(d['table_open_cache_overflows']):,} times in the last day, so tables "
                      f"were closed and reopened.", str(int(cur)), str(rec), sql, cfg))
    if (d.get("sort_merge_passes") or 0) > 1000:
        out.append(_f("sort_buffer_size", "info", "Sorts need extra merge passes",
                      f"{int(d['sort_merge_passes']):,} sort merge passes in the last day. Prefer indexes that return rows "
                      f"already sorted (see Index Advisor). Raise sort_buffer_size only a little: it's allocated per sort.",
                      v.get("sort_buffer_size"), "512K", "SET PERSIST sort_buffer_size = 524288;", "[mysqld]\nsort_buffer_size = 512K"))
    if str(v.get("slow_query_log", "")).upper() in ("OFF", "0"):
        out.append(_f("slow_query_log", "info", "Slow query log is off",
                      "With it on you can import the log here for exact statements and timings beyond Performance Schema.",
                      "OFF", "ON (long_query_time = 1)", "SET PERSIST slow_query_log = ON;\nSET PERSIST long_query_time = 1;",
                      "[mysqld]\nslow_query_log = ON\nlong_query_time = 1"))
    elif (_num(v.get("long_query_time")) or 0) >= 10:
        out.append(_f("long_query_time", "info", "Slow query threshold is high",
                      f"Only queries over {v.get('long_query_time')} s are logged.", v.get("long_query_time"), "1",
                      "SET PERSIST long_query_time = 1;", "[mysqld]\nlong_query_time = 1"))
    dl = _num(v.get("performance_schema_max_digest_length"))
    if dl is not None and dl <= 1024:
        out.append(_f("performance_schema_max_digest_length", "info", "Long queries are cut off in Performance Schema",
                      "Statements longer than 1024 bytes are truncated, so the Index Advisor can't analyze them. "
                      "Also raise max_digest_length to the same value. Needs a restart.",
                      str(int(dl)), "4096", None,
                      "[mysqld]\nperformance_schema_max_digest_length = 4096\nmax_digest_length = 4096", restart=True))
    if str(v.get("innodb_deadlock_detect", "ON")).upper() in ("OFF", "0"):
        out.append(_f("innodb_deadlock_detect", "warning", "Deadlock detection is off",
                      "Deadlocked transactions wait until innodb_lock_wait_timeout instead of failing fast. Only turn it off "
                      "on very high-concurrency systems that rely on a short lock wait timeout.",
                      "OFF", "ON", "SET PERSIST innodb_deadlock_detect = ON;", "[mysqld]\ninnodb_deadlock_detect = ON"))
    lwt = _num(v.get("innodb_lock_wait_timeout"))
    if lwt and lwt >= 50 and (d.get("lock_timeouts") or 0) > 0:
        out.append(_f("innodb_lock_wait_timeout", "info", "Lock wait timeouts are happening",
                      f"{int(d['lock_timeouts'])} lock wait timeout(s) in the last day, each after waiting {int(lwt)} s. "
                      f"Look at the Activity tab for blockers and keep transactions short; a lower timeout makes the "
                      f"application fail (and retry) sooner instead of hanging.",
                      str(int(lwt)), "10-20 (with retries in the application)",
                      "SET PERSIST innodb_lock_wait_timeout = 15;", "[mysqld]\ninnodb_lock_wait_timeout = 15"))
    if str(v.get("innodb_flush_log_at_trx_commit", "1")) not in ("1", ""):
        out.append(_f("innodb_flush_log_at_trx_commit", "info", "Commits are not fully durable",
                      "With a value other than 1, up to about a second of committed transactions can be lost in a crash. "
                      "That's a valid trade-off for speed; make sure it's intentional.",
                      v.get("innodb_flush_log_at_trx_commit"), "1 (if durability matters)",
                      "SET PERSIST innodb_flush_log_at_trx_commit = 1;", "[mysqld]\ninnodb_flush_log_at_trx_commit = 1"))
    return out


def postgres_findings(v, w, db_bytes, big_tables):
    out, d, avg, latest = [], w["deltas"], w["avg"], w["latest"]

    def alter(name, value, restart=False):
        sql = f"ALTER SYSTEM SET {name} = '{value}';\n" + ("-- then restart PostgreSQL" if restart else "SELECT pg_reload_conf();")
        return sql, f"{name} = '{value}'"

    sb = parse_bytes(v.get("shared_buffers"))
    hit = avg.get("cache_hit_pct")
    if sb and db_bytes and sb <= 256 * 1024 ** 2 and db_bytes > 2 * sb:
        rec = human(_round_up(min(db_bytes, 8 * 1024 ** 3), 256 * 1024 ** 2), "postgresql")
        sql, cfg = alter("shared_buffers", rec, restart=True)
        out.append(_f("shared_buffers", "warning" if (hit or 100) < 99 else "info", "shared_buffers is at a small default",
                      f"shared_buffers is {v.get('shared_buffers')} while the database is {db_bytes / 1024 ** 3:.1f} GB"
                      + (f" and the cache hit ratio averaged {hit:.1f}%" if hit is not None else "")
                      + ". The usual starting point is about 25% of the server's RAM.",
                      v.get("shared_buffers"), f"~25% of RAM (e.g. {rec})", sql, cfg, restart=True))
    temp_files, temp_bytes = d.get("tmp_disk"), d.get("temp_bytes")
    if temp_files and temp_files >= 100:
        wm = parse_bytes(v.get("work_mem")) or 4 * 1024 ** 2
        rec = human(int(min(max(wm * 2, 16 * 1024 ** 2), 128 * 1024 ** 2)), "postgresql")
        sql, cfg = alter("work_mem", rec)
        out.append(_f("work_mem", "warning", "Sorts and hashes spill to temporary files",
                      f"{int(temp_files):,} temporary files ({(temp_bytes or 0) / 1024 ** 3:.1f} GB) in the last day. work_mem "
                      f"applies per sort/hash per query, so raise it carefully, or set it only for the reporting role with "
                      f"ALTER ROLE ... SET work_mem.", v.get("work_mem"), rec, sql, cfg))
    req, timed = d.get("checkpoints_req"), d.get("checkpoints_timed")
    if req is not None and timed is not None and req + timed >= 10 and req / (req + timed) >= 0.2:
        mw = parse_bytes(v.get("max_wal_size")) or 1024 ** 3
        rec = human(int(mw * 2), "postgresql")
        sql, cfg = alter("max_wal_size", rec)
        out.append(_f("max_wal_size", "warning", "Checkpoints are forced by WAL volume",
                      f"{int(req)} of {int(req + timed)} checkpoints in the last day were requested early because WAL "
                      f"filled up, which causes I/O spikes.", v.get("max_wal_size"), rec, sql, cfg))
    if str(v.get("autovacuum", "on")).lower() == "off":
        sql, cfg = alter("autovacuum", "on")
        out.append(_f("autovacuum", "critical", "Autovacuum is off",
                      "Dead rows are never cleaned up automatically, tables bloat, and transaction ID wraparound becomes a risk.",
                      "off", "on", sql, cfg))
    sf = _num(v.get("autovacuum_vacuum_scale_factor"))
    if sf and sf >= 0.1 and big_tables:
        names = ", ".join(big_tables[:5])
        out.append(_f("autovacuum_vacuum_scale_factor", "info", "Large tables wait long for autovacuum",
                      f"With scale factor {sf}, a table is vacuumed only after {sf * 100:.0f}% of its rows change. For large, "
                      f"busy tables ({names}) set a smaller per-table value.", str(sf), "0.01-0.02 on large tables",
                      "\n".join(f"ALTER TABLE {t} SET (autovacuum_vacuum_scale_factor = 0.02);" for t in big_tables[:5]), None))
    rpc = _num(v.get("random_page_cost"))
    if rpc and rpc >= 4:
        sql, cfg = alter("random_page_cost", "1.1")
        out.append(_f("random_page_cost", "info", "Planner assumes spinning disks",
                      "random_page_cost = 4 suits hard disks. On SSD or cloud storage 1.1 makes the planner choose index scans "
                      "more readily.", v.get("random_page_cost"), "1.1 (SSD)", sql, cfg))
    itx = parse_ms(v.get("idle_in_transaction_session_timeout"))
    if (itx == 0 or itx is None) and ((latest.get("idle_in_txn") or 0) >= 1 or (latest.get("oldest_xact_sec") or 0) >= 3600):
        sql, cfg = alter("idle_in_transaction_session_timeout", "10min")
        out.append(_f("idle_in_transaction_session_timeout", "warning", "Sessions sit idle inside open transactions",
                      "Idle-in-transaction sessions hold locks and stop vacuum from cleaning up. A timeout ends them.",
                      v.get("idle_in_transaction_session_timeout"), "10min", sql, cfg))
    if str(v.get("track_io_timing", "on")).lower() == "off":
        sql, cfg = alter("track_io_timing", "on")
        out.append(_f("track_io_timing", "info", "I/O timing is not tracked",
                      "With it on, query statistics show how much time went to reading from disk. The overhead is small "
                      "on modern systems (check with pg_test_timing).", "off", "on", sql, cfg))
    lmd = parse_ms(v.get("log_min_duration_statement"))
    if lmd is not None and lmd < 0:
        sql, cfg = alter("log_min_duration_statement", "1s")
        out.append(_f("log_min_duration_statement", "info", "Slow statements are not logged",
                      "Logging statements over 1 s lets you import exact slow statements here.", "-1", "1s", sql, cfg))
    mc = _num(v.get("max_connections"))
    if mc and mc > 400:
        out.append(_f("max_connections", "info", "Very high max_connections",
                      f"{int(mc)} connections each take memory and slow snapshot handling. A pooler such as PgBouncer serves "
                      f"many clients with far fewer server connections.", str(int(mc)), "100-300 with a connection pooler",
                      None, None, restart=True))
    return out


def sqlserver_findings(v, w):
    out = []

    def conf(name, value):
        return (f"EXEC sp_configure 'show advanced options', 1; RECONFIGURE;\n"
                f"EXEC sp_configure '{name}', {value}; RECONFIGURE;")
    ctfp = _num(v.get("cost threshold for parallelism"))
    if ctfp is not None and ctfp <= 5:
        out.append(_f("cost threshold for parallelism", "warning", "Small queries go parallel",
                      "The default of 5 makes even cheap queries use parallel plans, wasting CPU and causing CXPACKET waits. "
                      "50 is a common starting point.", str(int(ctfp)), "50", conf("cost threshold for parallelism", 50)))
    maxdop = _num(v.get("max degree of parallelism"))
    if maxdop == 0:
        out.append(_f("max degree of parallelism", "info", "Parallelism is unlimited",
                      "MAXDOP 0 lets one query use every core. Microsoft recommends at most 8 (or the cores per NUMA node).",
                      "0", "8 or the cores per NUMA node", conf("max degree of parallelism", 8)))
    mem = _num(v.get("max server memory (MB)"))
    if mem is not None and mem >= 2147483647:
        out.append(_f("max server memory (MB)", "warning", "SQL Server may take all the machine's memory",
                      "max server memory is unlimited, so the operating system can be starved. Leave the OS roughly 10% "
                      "(at least 4 GB).", "unlimited", "total memory minus 10% (min 4 GB)",
                      conf("max server memory (MB)", "<total MB minus OS reserve>")))
    if _num(v.get("optimize for ad hoc workloads")) == 0:
        out.append(_f("optimize for ad hoc workloads", "info", "Single-use plans fill the plan cache",
                      "With this on, a plan is cached in full only when a statement runs a second time.", "0", "1",
                      conf("optimize for ad hoc workloads", 1)))
    ple = w["avg"].get("page_life_expectancy")
    if ple is not None and ple < 300:
        out.append(_f("page_life_expectancy", "warning", "Data stays in memory only briefly",
                      f"Pages stay in the buffer pool about {ple:.0f} s on average: the server re-reads data from disk often. "
                      f"More memory or better indexes (fewer scans) help.", f"{ple:.0f} s", "well above 300 s", None,
                      evidence="Page life expectancy, 24 h average"))
    grants = w["avg"].get("memory_grants_pending")
    if grants and grants >= 1:
        out.append(_f("memory_grants_pending", "warning", "Queries wait for memory",
                      "Queries are queuing for memory grants: large sorts or hashes compete for memory.",
                      f"{grants:.1f} waiting on average", "0", None))
    return out


def advise(server_id, engine, schema_data):
    v = (schema_data or {}).get("config") or {}
    w = window_counters(server_id)
    tables = (schema_data or {}).get("tables", [])
    data_bytes = sum((t.get("data_bytes") or 0) + (t.get("index_bytes") or 0) for t in tables)
    if engine == "mysql":
        findings = mysql_findings(v, w, data_bytes)
    elif engine == "sqlserver":
        findings = sqlserver_findings(v, w)
    else:
        db_bytes = w["latest"].get("db_size_bytes") or data_bytes
        big = [f'"{t["schema"]}"."{t["name"]}"' for t in sorted(tables, key=lambda t: -(t.get("rows") or 0))
               if (t.get("rows") or 0) >= 5_000_000 and ((t.get("stats") or {}).get("writes") or 0) > 0]
        findings = postgres_findings(v, w, db_bytes, big)
    order = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    shown = sorted(v.items())
    return {"engine": engine, "findings": findings, "settings": [{"name": k, "value": val} for k, val in shown],
            "samples_last_day": w["samples"], "collected_at": (schema_data or {}).get("collected_at")}
