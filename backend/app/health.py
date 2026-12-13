# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Turns raw counters into health metrics, and finds anomalies against each server's own history."""
import json
import statistics
from datetime import timedelta
from .storage import db, iso, utcnow

# key: (label, unit, which direction is bad: "up" / "down" / None, engines or None for both)
METRICS = {
    "throughput": ("Throughput", "ops/s", None, None),
    "avg_query_ms": ("Average query time", "ms", "up", None),
    "rows_read_per_sec": ("Rows read", "rows/s", None, None),
    "rows_written_per_sec": ("Rows written", "rows/s", None, None),
    "cache_hit_pct": ("Buffer cache hit ratio", "%", "down", None),
    "connections": ("Connections", "", "up", None),
    "connection_pct": ("Connections used", "%", "up", None),
    "active_sessions": ("Active sessions", "", "up", None),
    "long_running": ("Queries running > 30 s", "", "up", None),
    "blocked_sessions": ("Sessions waiting on locks", "", "up", None),
    "lock_waits_per_min": ("Row lock waits", "/min", "up", ("mysql", "sqlserver")),
    "avg_lock_wait_ms": ("Average row lock wait", "ms", "up", ("mysql", "sqlserver")),
    "lock_timeouts_per_min": ("Lock wait timeouts", "/min", "up", ("mysql", "sqlserver")),
    "deadlocks_per_min": ("Deadlocks", "/min", "up", None),
    "rollback_pct": ("Rollbacks", "%", "up", None),
    "tmp_disk_per_min": ("Temp tables/files on disk", "/min", "up", None),
    "slow_queries_per_min": ("Slow queries", "/min", "up", ("mysql",)),
    "idle_in_txn": ("Idle in transaction", "", "up", ("postgresql",)),
    "oldest_xact_sec": ("Oldest open transaction", "s", "up", ("postgresql",)),
    "replication_lag_sec": ("Replication lag", "s", "up", None),
    "checkpoints_req_per_hour": ("Requested checkpoints", "/h", "up", ("postgresql",)),
    "db_size_bytes": ("Database size", "bytes", None, ("postgresql", "sqlserver")),
    "page_life_expectancy": ("Page life expectancy", "s", "down", ("sqlserver",)),
    "memory_grants_pending": ("Memory grants pending", "", "up", ("sqlserver",)),
    "compilations_per_sec": ("SQL compilations", "/s", "up", ("sqlserver",)),
    "uptime_sec": ("Uptime", "s", None, None),
}

GAUGES = ("connections", "active_sessions", "long_running", "blocked_sessions", "idle_in_txn", "oldest_xact_sec",
          "longest_query_sec", "replication_lag_sec", "db_size_bytes", "uptime_sec", "page_life_expectancy",
          "memory_grants_pending")

# Fixed limits that matter regardless of history: (metric, op, value, severity, title)
STATIC_RULES = [
    ("connection_pct", ">=", 95, "critical", "Connections almost exhausted"),
    ("connection_pct", ">=", 85, "warning", "Connections running high"),
    ("cache_hit_pct", "<", 90, "warning", "Buffer cache hit ratio is low"),
    ("replication_lag_sec", ">=", 300, "critical", "Replica far behind"),
    ("replication_lag_sec", ">=", 60, "warning", "Replica lagging"),
    ("lock_timeouts_per_min", ">", 0, "warning", "Lock wait timeouts occurring"),
    ("deadlocks_per_min", ">", 0, "warning", "Deadlocks occurring"),
    ("blocked_sessions", ">=", 5, "warning", "Many sessions blocked on locks"),
    ("oldest_xact_sec", ">=", 3600, "warning", "Long-open transaction (blocks vacuum)"),
    ("long_running", ">=", 5, "warning", "Many long-running queries"),
]


def metric_defs():
    return [{"key": k, "label": v[0], "unit": v[1], "bad": v[2], "engines": v[3]} for k, v in METRICS.items()]


def compute_metrics(prev_raw, raw, dt_sec, query_delta=None):
    """Rates come from the change since the previous sample. A counter that went down means the
    server restarted or the statistics were reset, so rates are left out for that sample."""
    m = {k: raw.get(k) for k in GAUGES if raw.get(k) is not None}
    if raw.get("max_connections"):
        m["connection_pct"] = 100.0 * raw.get("connections", 0) / raw["max_connections"]
    if not prev_raw or not dt_sec or dt_sec <= 0:
        return m
    if raw.get("uptime_sec") is not None and prev_raw.get("uptime_sec") is not None and raw["uptime_sec"] < prev_raw["uptime_sec"]:
        return m

    def d(k):
        if raw.get(k) is None or prev_raw.get(k) is None:
            return None
        v = raw[k] - prev_raw[k]
        return v if v >= 0 else None

    def rate(k, per=1.0):
        v = d(k)
        return None if v is None else v / dt_sec * per

    m["throughput"] = rate("ops")
    m["rows_read_per_sec"] = rate("rows_read")
    m["rows_written_per_sec"] = rate("rows_written")
    reads, reqs = d("cache_reads"), d("cache_requests")
    if reads is not None and reqs:
        m["cache_hit_pct"] = max(0.0, 100.0 * (1 - reads / reqs))
    m["tmp_disk_per_min"] = rate("tmp_disk", 60)
    m["slow_queries_per_min"] = rate("slow_queries", 60)
    m["lock_waits_per_min"] = rate("lock_waits", 60)
    waits, wait_ms = d("lock_waits"), d("lock_wait_ms")
    if waits and wait_ms is not None:
        m["avg_lock_wait_ms"] = wait_ms / waits
    m["lock_timeouts_per_min"] = rate("lock_timeouts", 60)
    m["deadlocks_per_min"] = rate("deadlocks", 60)
    m["checkpoints_req_per_hour"] = rate("checkpoints_req", 3600)
    m["compilations_per_sec"] = rate("compilations")
    c, r = d("commits"), d("rollbacks")
    if c is not None and r is not None and (c + r) > 0:
        m["rollback_pct"] = 100.0 * r / (c + r)
    if query_delta and query_delta.get("calls"):
        m["avg_query_ms"] = query_delta["total_ms"] / query_delta["calls"]
    return {k: v for k, v in m.items() if v is not None}


def _compare(value, op, limit):
    return {">": value > limit, ">=": value >= limit, "<": value < limit, "<=": value <= limit}[op]


def custom_rules(server_id):
    """Limits the user set in Settings -> Alerts & reports, e.g. avg_query_ms > 500 (critical).
    A rule without server_id applies to every server. Critical rules are checked first."""
    from .storage import get_setting
    out = []
    for r in get_setting("alert_rules") or []:
        try:
            if r.get("enabled", True) is False or r.get("metric") not in METRICS or r.get("op") not in (">", ">=", "<", "<="):
                continue
            if r.get("server_id") not in (None, "", 0) and int(r["server_id"]) != int(server_id):
                continue
            label, unit = METRICS[r["metric"]][0], METRICS[r["metric"]][1]
            out.append((r["metric"], r["op"], float(r["value"]), r.get("severity") or "warning",
                        f"{label} {r['op']} {r['value']}{unit} (your limit)"))
        except (TypeError, ValueError):
            continue
    return sorted(out, key=lambda x: x[3] != "critical")


def _fmt(v):
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"


def detect_anomalies(server_id, engine, now=None):
    """Compare the last 15 minutes with the previous 7 days (median and MAD, which ignore
    outliers), plus fixed safety limits. Opens, updates and resolves rows in `anomalies`."""
    now = now or utcnow()
    recent_from, base_from = now - timedelta(minutes=15), now - timedelta(days=7)
    with db() as c:
        rows = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                         (server_id, iso(base_from))).fetchall()
    recent, base = {}, {}
    for r in rows:
        bucket = recent if r["collected_at"] >= iso(recent_from) else base
        for k, v in json.loads(r["metrics"]).items():
            if isinstance(v, (int, float)):
                bucket.setdefault(k, []).append(float(v))
    found = {}
    rules = custom_rules(server_id) + STATIC_RULES
    for key, (label, unit, bad, engines) in METRICS.items():
        if engines and engine not in engines:
            continue
        vals = recent.get(key)
        if not vals:
            continue
        current = statistics.fmean(vals)
        for metric, op, limit, sev, title in rules:
            if metric == key and _compare(current, op, limit) and key not in found:
                found[key] = {"severity": sev, "kind": "threshold", "title": title, "value": current, "baseline": None,
                              "detail": f"{label} is {_fmt(current)}{unit} (limit {op} {limit}{unit})."}
        hist = base.get(key, [])
        if bad is None or len(hist) < 30 or len(vals) < 3 or key in found:
            continue
        med = statistics.median(hist)
        mad = statistics.median([abs(x - med) for x in hist]) * 1.4826
        floor = max(abs(med) * 0.05, 1e-6)
        z = (current - med) / max(mad, floor)
        if bad == "down":
            z = -z
        rel = abs(current - med) / max(abs(med), 1e-6)
        if z >= 4 and rel >= 0.5 and abs(current - med) > _min_abs(key):
            found[key] = {"severity": "critical" if z >= 8 else "warning", "kind": "baseline",
                          "title": f"{label} {'higher' if current > med else 'lower'} than usual", "value": current,
                          "baseline": med,
                          "detail": f"{label} averaged {_fmt(current)}{unit} over the last 15 minutes; its 7-day median is {_fmt(med)}{unit}."}
    to_notify = []
    with db() as c:
        open_rows = {r["metric"]: r for r in c.execute(
            "SELECT * FROM anomalies WHERE server_id=? AND resolved_at IS NULL AND kind<>'query'", (server_id,)).fetchall()}
        for key, a in found.items():
            if key in open_rows:
                if a["severity"] == "critical" and open_rows[key]["severity"] != "critical":
                    to_notify.append({**a, "metric": key})
                c.execute("UPDATE anomalies SET severity=?, title=?, detail=?, value=?, baseline=?, last_seen=? WHERE id=?",
                          (a["severity"], a["title"], a["detail"], a["value"], a["baseline"], iso(now), open_rows[key]["id"]))
            else:
                to_notify.append({**a, "metric": key})
                c.execute("INSERT INTO anomalies(server_id,metric,severity,kind,title,detail,value,baseline,first_seen,last_seen) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?)", (server_id, key, a["severity"], a["kind"], a["title"], a["detail"],
                                                          a["value"], a["baseline"], iso(now), iso(now)))
        for key, r in open_rows.items():
            if key not in found and key in recent:
                c.execute("UPDATE anomalies SET resolved_at=? WHERE id=?", (iso(now), r["id"]))
        name = c.execute("SELECT name FROM servers WHERE id=?", (server_id,)).fetchone()
    if to_notify:
        from .alerts import notify
        for a in to_notify:
            notify(name["name"] if name else None, a, server_id)
    return found


def _min_abs(key):
    """Ignore tiny absolute changes (e.g. 0.01 -> 0.03 lock waits per minute)."""
    return {"avg_query_ms": 1, "active_sessions": 2, "connections": 5, "blocked_sessions": 1, "long_running": 1,
            "lock_waits_per_min": 1, "avg_lock_wait_ms": 20, "tmp_disk_per_min": 1, "slow_queries_per_min": 1,
            "rollback_pct": 2, "idle_in_txn": 2, "oldest_xact_sec": 60, "replication_lag_sec": 5,
            "checkpoints_req_per_hour": 1, "cache_hit_pct": 1, "connection_pct": 5}.get(key, 0)


def detect_query_regressions(server_id, now=None, limit=20):
    """Query patterns whose average time in the last hour is at least twice their 7-day average."""
    now = now or utcnow()
    hour, week = iso(now - timedelta(hours=1)), iso(now - timedelta(days=7))
    with db() as c:
        rows = c.execute("""
            SELECT d.qkey, s.query_text,
                   SUM(CASE WHEN d.collected_at >= ? THEN d.calls END) AS r_calls,
                   SUM(CASE WHEN d.collected_at >= ? THEN d.total_ms END) AS r_ms,
                   SUM(CASE WHEN d.collected_at < ? THEN d.calls END) AS b_calls,
                   SUM(CASE WHEN d.collected_at < ? THEN d.total_ms END) AS b_ms
            FROM query_deltas d JOIN query_stats s ON s.server_id=d.server_id AND s.qkey=d.qkey
            WHERE d.server_id=? AND d.collected_at >= ?
            GROUP BY d.qkey, s.query_text""", (hour, hour, hour, hour, server_id, week)).fetchall()
    out = []
    for r in rows:
        if (r["r_calls"] or 0) < 20 or (r["b_calls"] or 0) < 50:
            continue
        recent_mean, base_mean = r["r_ms"] / r["r_calls"], r["b_ms"] / r["b_calls"]
        if base_mean > 0 and recent_mean >= 2 * base_mean and recent_mean - base_mean >= 5:
            out.append({"qkey": r["qkey"], "query_text": (r["query_text"] or "")[:1000], "recent_mean_ms": recent_mean,
                        "baseline_mean_ms": base_mean, "ratio": recent_mean / base_mean, "recent_calls": r["r_calls"],
                        "extra_ms_last_hour": (recent_mean - base_mean) * r["r_calls"]})
    out.sort(key=lambda x: -x["extra_ms_last_hour"])
    return out[:limit]
