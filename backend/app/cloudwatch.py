# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Amazon RDS / Aurora host metrics from CloudWatch (CPU, memory, storage, IOPS, latency),
plus the disk-full forecast used by alerts. Credentials: an access key saved for the server, or
the standard AWS chain (instance profile, ECS task role, environment) when none is saved."""
import json
import logging
from datetime import timedelta
from .storage import db, iso, utcnow, get_state, set_state, server_options
from .security import decrypt_secret

log = logging.getLogger("dpa.cloudwatch")
EVERY_SEC = 300

# CloudWatch name, our key, unit, scale
INSTANCE_METRICS = [
    ("CPUUtilization", "cpu_pct", "%", 1),
    ("FreeableMemory", "freeable_memory_bytes", "bytes", 1),
    ("FreeStorageSpace", "free_storage_bytes", "bytes", 1),
    ("FreeLocalStorage", "free_local_storage_bytes", "bytes", 1),
    ("ReadIOPS", "read_iops", "/s", 1),
    ("WriteIOPS", "write_iops", "/s", 1),
    ("ReadLatency", "read_latency_ms", "ms", 1000),
    ("WriteLatency", "write_latency_ms", "ms", 1000),
    ("DiskQueueDepth", "disk_queue_depth", "", 1),
    ("DatabaseConnections", "db_connections", "", 1),
    ("ReplicaLag", "replica_lag_sec", "s", 1),
    ("NetworkReceiveThroughput", "net_in_bytes_sec", "bytes/s", 1),
    ("NetworkTransmitThroughput", "net_out_bytes_sec", "bytes/s", 1),
    ("CPUCreditBalance", "cpu_credit_balance", "", 1),
]
CLUSTER_METRICS = [("VolumeBytesUsed", "volume_bytes_used", "bytes", 1)]
LABELS = {
    "cpu_pct": "CPU", "freeable_memory_bytes": "Freeable memory", "free_storage_bytes": "Free storage",
    "free_local_storage_bytes": "Free local storage", "read_iops": "Read IOPS", "write_iops": "Write IOPS",
    "read_latency_ms": "Read latency", "write_latency_ms": "Write latency", "disk_queue_depth": "Disk queue depth",
    "db_connections": "Connections (CloudWatch)", "replica_lag_sec": "Replica lag (CloudWatch)",
    "net_in_bytes_sec": "Network in", "net_out_bytes_sec": "Network out", "cpu_credit_balance": "CPU credit balance",
    "volume_bytes_used": "Aurora volume used",
}


def config(server):
    cw = server_options(server).get("cloudwatch") or {}
    return cw if cw.get("enabled") and cw.get("region") and (cw.get("instance_id") or cw.get("cluster_id")) else None


def _client(cw, service="cloudwatch"):
    try:
        import boto3
    except ImportError:
        raise RuntimeError("boto3 is not installed in this image.")
    kwargs = {"region_name": cw["region"]}
    if cw.get("access_key_id") and cw.get("secret_access_key_enc"):
        kwargs["aws_access_key_id"] = cw["access_key_id"]
        kwargs["aws_secret_access_key"] = decrypt_secret(cw["secret_access_key_enc"])
    return boto3.client(service, **kwargs)


def fetch(cw, minutes=15):
    """Latest value of each metric. Raises on credential or permission errors."""
    client = _client(cw)
    queries, keys = [], {}
    end = utcnow()
    for dim_name, dim_val, metrics in (("DBInstanceIdentifier", cw.get("instance_id"), INSTANCE_METRICS),
                                       ("DBClusterIdentifier", cw.get("cluster_id"), CLUSTER_METRICS)):
        if not dim_val:
            continue
        for name, key, _unit, scale in metrics:
            qid = f"m{len(queries)}"
            keys[qid] = (key, scale)
            queries.append({"Id": qid, "ReturnData": True, "MetricStat": {
                "Metric": {"Namespace": "AWS/RDS", "MetricName": name, "Dimensions": [{"Name": dim_name, "Value": dim_val}]},
                "Period": 60 if name != "VolumeBytesUsed" else 300, "Stat": "Average"}})
    res = client.get_metric_data(MetricDataQueries=queries, StartTime=end - timedelta(minutes=minutes), EndTime=end,
                                 ScanBy="TimestampDescending")
    out = {}
    for r in res.get("MetricDataResults", []):
        if r.get("Values"):
            key, scale = keys[r["Id"]]
            out[key] = float(r["Values"][0]) * scale
    if cw.get("instance_id"):
        try:
            inst = _client(cw, "rds").describe_db_instances(DBInstanceIdentifier=cw["instance_id"])["DBInstances"][0]
            if inst.get("AllocatedStorage"):
                out["allocated_storage_bytes"] = float(inst["AllocatedStorage"]) * 1024 ** 3
            if inst.get("MaxAllocatedStorage"):
                out["max_allocated_storage_bytes"] = float(inst["MaxAllocatedStorage"]) * 1024 ** 3
        except Exception:
            pass  # rds:DescribeDBInstances is optional
    return out


def collect(server, force=False):
    cw = config(server)
    if not cw:
        return None
    last = get_state(server["id"], "cloudwatch_last")
    now = utcnow()
    if not force and last and last > iso(now - timedelta(seconds=EVERY_SEC - 5)):
        return None
    set_state(server["id"], "cloudwatch_last", iso(now))
    try:
        values = fetch(cw)
        set_state(server["id"], "cloudwatch_error", None)
    except Exception as e:
        set_state(server["id"], "cloudwatch_error", f"{type(e).__name__}: {e}"[:500])
        log.warning("CloudWatch for server %s failed: %s", server["id"], e)
        return None
    if values:
        with db() as c:
            c.execute("INSERT INTO cloud_metrics(server_id,collected_at,metrics) VALUES(?,?,?)",
                      (server["id"], iso(now), json.dumps(values)))
    return values


def series(server_id, hours=24):
    with db() as c:
        rows = c.execute("SELECT collected_at, metrics FROM cloud_metrics WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                         (server_id, iso(utcnow() - timedelta(hours=hours)))).fetchall()
    defs = [{"key": k, "label": LABELS[k], "unit": u if u != "bytes/s" else "bytes"} for _, k, u, _ in INSTANCE_METRICS + CLUSTER_METRICS]
    return {"points": [{"t": r["collected_at"], **json.loads(r["metrics"])} for r in rows], "defs": defs,
            "error": get_state(server_id, "cloudwatch_error")}


# ------------------------------------------------------------------ disk forecast

def _slope_per_day(points):
    """Least-squares slope of (time, value) in value per day."""
    from datetime import datetime
    if len(points) < 6:
        return None
    t0 = datetime.fromisoformat(points[0][0])
    xs = [(datetime.fromisoformat(t) - t0).total_seconds() / 86400 for t, _ in points]
    ys = [v for _, v in points]
    if xs[-1] - xs[0] < 0.25:
        return None  # need at least six hours of history
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else None


def forecast(server):
    """Days until the disk is full, from CloudWatch free storage or the disk size set for the server."""
    sid = server["id"]
    since = iso(utcnow() - timedelta(days=7))
    with db() as c:
        cw_rows = c.execute("SELECT collected_at, metrics FROM cloud_metrics WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                            (sid, since)).fetchall()
    free = [(r["collected_at"], json.loads(r["metrics"]).get("free_storage_bytes")) for r in cw_rows]
    free = [(t, v) for t, v in free if isinstance(v, (int, float))]
    if free:
        slope = _slope_per_day(free)
        now_free = free[-1][1]
        days = now_free / -slope if slope and slope < 0 else None
        return {"source": "cloudwatch", "free_bytes": now_free, "change_per_day": slope, "days_left": days}
    size_gb = server_options(server).get("disk_size_gb")
    if not size_gb:
        return None
    with db() as c:
        rows = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                         (sid, since)).fetchall()
        used = [(r["collected_at"], json.loads(r["metrics"]).get("db_size_bytes")) for r in rows[::10]]
        used = [(t, v) for t, v in used if isinstance(v, (int, float))]
        if not used:
            used = [(r["collected_at"], r["bytes"]) for r in c.execute(
                "SELECT collected_at, SUM(COALESCE(data_bytes,0)+COALESCE(index_bytes,0)) AS bytes FROM table_sizes "
                "WHERE server_id=? AND collected_at>=? GROUP BY collected_at ORDER BY collected_at", (sid, since))]
    if not used:
        return None
    cap = float(size_gb) * 1024 ** 3
    slope = _slope_per_day(used)
    now_free = cap - used[-1][1]
    days = now_free / slope if slope and slope > 0 else None
    return {"source": "disk size", "free_bytes": now_free, "change_per_day": -slope if slope else None, "days_left": days}


def check_disk(server):
    f = forecast(server)
    if not f:
        return None
    from .alerts import emit
    days, free_gb = f.get("days_left"), (f.get("free_bytes") or 0) / 1024 ** 3
    if f.get("free_bytes") is not None and f["free_bytes"] <= 0:
        emit(server["id"], "disk", "critical", "Disk is full", f"Free space is {free_gb:.1f} GB.", dedupe_key="disk:full",
             repeat_hours=6)
    elif days is not None and days < 14:
        sev = "critical" if days < 3 else "warning"
        emit(server["id"], "disk", sev, f"Disk full in about {days:.0f} day(s)" if days >= 1 else "Disk full within a day",
             f"{free_gb:.1f} GB free, shrinking by {abs(f['change_per_day'] or 0) / 1024 ** 3:.2f} GB per day "
             f"(from {f['source']}).", dedupe_key=f"disk:{sev}", repeat_hours=24)
    return f
