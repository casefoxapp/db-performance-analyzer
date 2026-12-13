# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Query regression detection: plan snapshots for the busiest query patterns (a plan change is
often the cause of a sudden slowdown) and alerts for patterns that got much slower, linked to
the release marker just before."""
import hashlib
import json
import logging
from datetime import timedelta
from .storage import db, iso, utcnow

log = logging.getLogger("dpa.plans")
PLAN_EVERY_HOURS = 6
TOP_PATTERNS = 25
_SIG_KEYS = ("Node Type", "Relation Name", "Index Name", "Join Type", "Strategy", "Parent Relationship", "Scan Direction",
             "table_name", "access_type", "key", "using_join_buffer", "using_filesort", "using_temporary_table",
             "PhysicalOp", "LogicalOp", "Table", "Index")


def _walk(node, out, depth=0):
    if isinstance(node, dict):
        toks = [f"{k}={node[k]}" for k in _SIG_KEYS if k in node and not isinstance(node[k], (dict, list))]
        if toks:
            out.append((depth, toks, node))
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                _walk(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _walk(v, out, depth)


def signature(plan):
    """Shape of a plan without costs or row estimates, so only real plan changes differ."""
    items = []
    _walk(plan, items)
    flat = "|".join(f"{d}:{','.join(t)}" for d, t, _ in items)
    return hashlib.sha1(flat.encode()).hexdigest()[:16], _summary(items)


def _summary(items):
    parts = []
    for _, _, n in items:
        if "Node Type" in n:
            s = n["Node Type"]
            if n.get("Relation Name"):
                s += f" on {n['Relation Name']}"
            if n.get("Index Name"):
                s += f" using {n['Index Name']}"
            parts.append(s)
        elif "table_name" in n:
            s = f"{n['table_name']}: {n.get('access_type', '?')}"
            if n.get("key"):
                s += f" ({n['key']})"
            parts.append(s)
    return " → ".join(parts)[:600]


def explain_pattern(server, conn, row, version_num=0):
    """Plan for one stored query pattern, or None when it can't be explained safely."""
    from .advisors.sql_analysis import statement_kind, prepare_sql
    if server["db_type"] == "postgresql":
        sql, problem = prepare_sql(row["query_text"] or "", "postgresql")
        if problem or statement_kind(sql) != "select":
            return None
        from .collectors import postgresql as pg
        plan, _ = pg.explain(conn, sql, version_num)
        return plan
    if server["db_type"] == "mysql":
        sample = row["sample_text"]
        if not sample or sample.rstrip().endswith("...") or statement_kind(sample) != "select":
            return None
        from .collectors import mysql as my
        return my.explain(conn, sample, row["schema_name"])
    if server["db_type"] == "sqlserver":
        sample = row["sample_text"]
        if not sample or "@" in sample or statement_kind(sample) != "select":
            return None
        from .collectors import sqlserver as ms
        return ms.explain(conn, sample)
    return None


def capture(server, conn, schema=None, now=None):
    """Snapshot plans of the busiest patterns; records a row only when a plan's shape changes.
    Returns the plan changes found."""
    now = now or utcnow()
    sid = server["id"]
    with db() as c:
        rows = c.execute("""
            SELECT s.qkey, s.query_text, s.sample_text, s.schema_name, SUM(d.calls) AS calls, SUM(d.total_ms) AS total_ms
            FROM query_deltas d JOIN query_stats s ON s.server_id=d.server_id AND s.qkey=d.qkey
            WHERE d.server_id=? AND d.collected_at>=? GROUP BY s.qkey ORDER BY total_ms DESC LIMIT ?""",
                         (sid, iso(now - timedelta(hours=24)), TOP_PATTERNS)).fetchall()
    version_num = (schema or {}).get("version_num") or 0
    changes = []
    for r in rows:
        try:
            plan = explain_pattern(server, conn, r, version_num)
        except Exception as e:
            log.debug("plan capture skipped for %s: %s", r["qkey"], e)
            continue
        if not plan:
            continue
        sig, summary = signature(plan)
        mean = (r["total_ms"] or 0) / r["calls"] if r["calls"] else None
        with db() as c:
            last = c.execute("SELECT signature, summary, captured_at, mean_ms FROM plan_history WHERE server_id=? AND qkey=? "
                             "ORDER BY id DESC LIMIT 1", (sid, r["qkey"])).fetchone()
            if last and last["signature"] == sig:
                continue
            c.execute("INSERT INTO plan_history(server_id,qkey,captured_at,signature,summary,plan,mean_ms) VALUES(?,?,?,?,?,?,?)",
                      (sid, r["qkey"], iso(now), sig, summary, json.dumps(plan, default=str)[:200000], mean))
        if last:
            changes.append({"qkey": r["qkey"], "query_text": r["query_text"], "old": last["summary"], "new": summary,
                            "old_mean_ms": last["mean_ms"], "new_mean_ms": mean})
    for ch in changes:
        from .alerts import emit
        from .markers import nearest_before
        mk = nearest_before(sid, now)
        slower = ch["old_mean_ms"] and ch["new_mean_ms"] and ch["new_mean_ms"] > 1.3 * ch["old_mean_ms"]
        emit(sid, "regression", "warning" if slower else "info", "Query plan changed",
             f"{(ch['query_text'] or '')[:200]}\nBefore: {ch['old']}\nNow: {ch['new']}"
             + (f"\nAverage time {ch['old_mean_ms']:.1f} ms → {ch['new_mean_ms']:.1f} ms." if slower else "")
             + (f"\nRelease just before: {mk['version'] or mk['title']} at {mk['at']}." if mk else ""),
             dedupe_key=f"plan:{ch['qkey']}", tab="queries", repeat_hours=24)
    return changes


def history(server_id, qkey=None, days=30):
    since = iso(utcnow() - timedelta(days=days))
    with db() as c:
        if qkey:
            rows = c.execute("SELECT id, qkey, captured_at, signature, summary, mean_ms FROM plan_history WHERE server_id=? AND qkey=? "
                             "ORDER BY id DESC LIMIT 50", (server_id, qkey)).fetchall()
            return [dict(r) for r in rows]
        # patterns whose plan changed: more than one signature on record
        rows = c.execute("""
            SELECT p.qkey, s.query_text, COUNT(*) AS plans, MAX(p.captured_at) AS changed_at
            FROM plan_history p LEFT JOIN query_stats s ON s.server_id=p.server_id AND s.qkey=p.qkey
            WHERE p.server_id=? GROUP BY p.qkey HAVING COUNT(*) > 1 AND MAX(p.captured_at) >= ? ORDER BY changed_at DESC LIMIT 50""",
                         (server_id, since)).fetchall()
        out = []
        for r in rows:
            two = c.execute("SELECT captured_at, summary, mean_ms FROM plan_history WHERE server_id=? AND qkey=? ORDER BY id DESC LIMIT 2",
                            (server_id, r["qkey"])).fetchall()
            out.append({**dict(r), "query_text": (r["query_text"] or "")[:1000], "now": dict(two[0]), "before": dict(two[1])})
    return out


def regressions_with_releases(server_id, now=None):
    """Current regressions, each with the release marker just before (if any) and whether its plan changed."""
    from .health import detect_query_regressions
    from .markers import nearest_before
    now = now or utcnow()
    regs = detect_query_regressions(server_id, now)
    mk = nearest_before(server_id, now, within_hours=24)
    with db() as c:
        for r in regs:
            r["release"] = {"id": mk["id"], "title": mk["title"], "version": mk["version"], "at": mk["at"]} if mk else None
            n = c.execute("SELECT COUNT(*) FROM plan_history WHERE server_id=? AND qkey=? AND captured_at>=?",
                          (server_id, r["qkey"], iso(now - timedelta(days=2)))).fetchone()[0]
            first = c.execute("SELECT COUNT(*) FROM plan_history WHERE server_id=? AND qkey=?", (server_id, r["qkey"])).fetchone()[0]
            r["plan_changed"] = bool(n and first > 1)
    return regs


def alert_regressions(server_id, now=None):
    from .alerts import emit
    for r in regressions_with_releases(server_id, now):
        rel = r.get("release")
        emit(server_id, "regression", "warning" if r["ratio"] < 5 else "critical",
             f"Query {r['ratio']:.1f}× slower than usual",
             f"{r['recent_mean_ms']:.1f} ms now vs {r['baseline_mean_ms']:.1f} ms over 7 days, {r['recent_calls']:.0f} calls in the last hour."
             + (" Its plan changed." if r.get("plan_changed") else "")
             + (f" Release just before: {rel['version'] or rel['title']} at {rel['at']}." if rel else "")
             + f"\n{r['query_text'][:300]}", dedupe_key=f"reg:{r['qkey']}", tab="queries", repeat_hours=24)
