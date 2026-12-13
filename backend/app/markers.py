# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Release markers (deployments, migrations, config rollouts) and the API tokens a deploy
pipeline uses to post them. Each marker gets an automatic before/after comparison."""
import hashlib
import json
import secrets
import statistics
from datetime import datetime, timedelta
from .storage import db, iso, utcnow

TOKEN_PREFIX = "dpa_"


# ------------------------------------------------------------------ API tokens

def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def create_token(name, created_by=None):
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    with db() as c:
        tid = c.execute("INSERT INTO api_tokens(name,prefix,token_hash,created_at,created_by) VALUES(?,?,?,?,?)",
                        (name, raw[:10], _hash(raw), iso(), created_by)).lastrowid
    return tid, raw


def check_token(raw):
    if not raw or not raw.startswith(TOKEN_PREFIX):
        return None
    with db() as c:
        row = c.execute("SELECT id, name FROM api_tokens WHERE token_hash=?", (_hash(raw),)).fetchone()
        if row:
            c.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (iso(), row["id"]))
    return dict(row) if row else None


def list_tokens():
    with db() as c:
        return [dict(r) for r in c.execute("SELECT id, name, prefix, created_at, created_by, last_used_at FROM api_tokens ORDER BY id")]


def delete_token(token_id):
    with db() as c:
        c.execute("DELETE FROM api_tokens WHERE id=?", (token_id,))


# ------------------------------------------------------------------ markers

def _parse_time(at):
    if not at:
        return utcnow()
    dt = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        from datetime import timezone
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def resolve_server(server):
    """Accept a server id or name; None means the marker applies to every server."""
    if server in (None, "", "*", "all"):
        return None
    with db() as c:
        if str(server).isdigit():
            row = c.execute("SELECT id FROM servers WHERE id=?", (int(server),)).fetchone()
        else:
            row = c.execute("SELECT id FROM servers WHERE name=? COLLATE NOCASE", (str(server),)).fetchone()
    if not row:
        raise ValueError(f"Unknown server: {server}")
    return row["id"]


def create(title, server=None, at=None, version=None, url=None, source="manual", created_by=None):
    server_id = resolve_server(server)
    when = _parse_time(at)
    with db() as c:
        mid = c.execute("INSERT INTO markers(server_id,at,created_at,title,version,url,source,created_by) VALUES(?,?,?,?,?,?,?,?)",
                        (server_id, iso(when), iso(), title.strip()[:200], (version or "").strip()[:80] or None,
                         (url or "").strip()[:500] or None, source, created_by)).lastrowid
    from .alerts import emit
    emit(server_id, "release", "info", f"Release: {(version or title).strip()}",
         f"{title.strip()}" + (f" ({url})" if url else "") + ". A before/after comparison appears in the app about an hour later.",
         tab="releases")
    return mid


def list_markers(server_id=None, hours=24 * 30, limit=200):
    since = iso(utcnow() - timedelta(hours=hours))
    with db() as c:
        if server_id:
            rows = c.execute("SELECT * FROM markers WHERE (server_id=? OR server_id IS NULL) AND at>=? ORDER BY at DESC LIMIT ?",
                             (server_id, since, limit)).fetchall()
        else:
            rows = c.execute("SELECT m.*, s.name AS server_name FROM markers m LEFT JOIN servers s ON s.id=m.server_id "
                             "WHERE at>=? ORDER BY at DESC LIMIT ?", (since, limit)).fetchall()
    return [dict(r) for r in rows]


def delete(marker_id):
    with db() as c:
        c.execute("DELETE FROM markers WHERE id=?", (marker_id,))


def nearest_before(server_id, when, within_hours=24):
    with db() as c:
        row = c.execute("SELECT * FROM markers WHERE (server_id=? OR server_id IS NULL) AND at<=? AND at>=? ORDER BY at DESC LIMIT 1",
                        (server_id, iso(when), iso(when - timedelta(hours=within_hours)))).fetchone()
    return dict(row) if row else None


IMPACT_METRICS = ("avg_query_ms", "throughput", "active_sessions", "cache_hit_pct", "blocked_sessions", "deadlocks_per_min",
                  "rows_read_per_sec", "tmp_disk_per_min")


def impact(server_id, marker_id, window_hours=2.0):
    """Compare the window before a release with the window after it (cut short at the next marker)."""
    with db() as c:
        m = c.execute("SELECT * FROM markers WHERE id=?", (marker_id,)).fetchone()
        if not m:
            return None
        m = dict(m)
        at = _parse_time(m["at"])
        nxt = c.execute("SELECT at FROM markers WHERE (server_id=? OR server_id IS NULL) AND at>? AND id<>? ORDER BY at LIMIT 1",
                        (server_id, m["at"], marker_id)).fetchone()
        end = min(utcnow(), at + timedelta(hours=window_hours))
        if nxt:
            end = min(end, _parse_time(nxt["at"]))
        start = at - timedelta(hours=window_hours)
        samples = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? AND collected_at>=? AND collected_at<?",
                            (server_id, iso(start), iso(end))).fetchall()
        q = c.execute("""
            SELECT d.qkey, s.query_text,
                   SUM(CASE WHEN d.collected_at < ? THEN d.calls END) AS b_calls, SUM(CASE WHEN d.collected_at < ? THEN d.total_ms END) AS b_ms,
                   SUM(CASE WHEN d.collected_at >= ? THEN d.calls END) AS a_calls, SUM(CASE WHEN d.collected_at >= ? THEN d.total_ms END) AS a_ms
            FROM query_deltas d JOIN query_stats s ON s.server_id=d.server_id AND s.qkey=d.qkey
            WHERE d.server_id=? AND d.collected_at>=? AND d.collected_at<? GROUP BY d.qkey, s.query_text""",
                      (iso(at), iso(at), iso(at), iso(at), server_id, iso(start), iso(end))).fetchall()
    before, after = {}, {}
    for r in samples:
        bucket = before if r["collected_at"] < iso(at) else after
        for k, v in json.loads(r["metrics"]).items():
            if k in IMPACT_METRICS and isinstance(v, (int, float)):
                bucket.setdefault(k, []).append(float(v))
    metrics = []
    for k in IMPACT_METRICS:
        b, a = before.get(k), after.get(k)
        if b and a:
            bm, am = statistics.fmean(b), statistics.fmean(a)
            metrics.append({"key": k, "before": bm, "after": am,
                            "change_pct": (100.0 * (am - bm) / abs(bm)) if bm else None})
    slower, faster, new = [], [], []
    for r in q:
        bc, ac = r["b_calls"] or 0, r["a_calls"] or 0
        text = (r["query_text"] or "")[:600]
        if ac >= 10 and bc == 0:
            new.append({"qkey": r["qkey"], "query_text": text, "calls": ac, "mean_ms": (r["a_ms"] or 0) / ac,
                        "total_ms": r["a_ms"] or 0})
            continue
        if ac < 10 or bc < 10:
            continue
        bm, am = (r["b_ms"] or 0) / bc, (r["a_ms"] or 0) / ac
        item = {"qkey": r["qkey"], "query_text": text, "before_ms": bm, "after_ms": am, "calls_after": ac,
                "ratio": am / bm if bm else None}
        if bm > 0 and am >= 1.5 * bm and am - bm >= 2:
            slower.append(item)
        elif am > 0 and bm >= 1.5 * am and bm - am >= 2:
            faster.append(item)
    slower.sort(key=lambda x: -((x["after_ms"] - x["before_ms"]) * x["calls_after"]))
    faster.sort(key=lambda x: -((x["before_ms"] - x["after_ms"]) * x["calls_after"]))
    new.sort(key=lambda x: -x["total_ms"])
    avg = next((x for x in metrics if x["key"] == "avg_query_ms"), None)
    hours_after = (end - at).total_seconds() / 3600
    if hours_after < 0.25 or not before:
        verdict = "waiting"
    elif slower and (not avg or (avg["change_pct"] or 0) >= 10):
        verdict = "worse"
    elif avg and (avg["change_pct"] or 0) <= -10 and not slower:
        verdict = "better"
    else:
        verdict = "neutral"
    return {"marker": m, "window": {"before_from": iso(start), "at": iso(at), "after_to": iso(end), "hours_after": hours_after},
            "metrics": metrics, "slower": slower[:15], "faster": faster[:10], "new_queries": new[:10], "verdict": verdict}
