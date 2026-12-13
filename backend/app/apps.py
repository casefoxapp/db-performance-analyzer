# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Workload by application. Each query pattern is assigned to an application by, in order:
the server's own rules, a tag in an SQL comment (/* app:billing */, or sqlcommenter's
application='billing', controller=..., route=...), and finally its schema."""
import re
from datetime import timedelta
from .storage import db, iso, utcnow

_COMMENT = re.compile(r"/\*(.*?)\*/|--([^\n]*)", re.S)
_PAIR = re.compile(r"\b([A-Za-z_][\w.\-]*)\s*[:=]\s*(?:'([^']*)'|\"([^\"]*)\"|([\w.\-/:@]+))")
APP_KEYS = ("app", "application", "application_name", "service", "svc", "component")
DETAIL_KEYS = ("controller", "route", "action", "job", "module", "endpoint", "framework")


def comment_tags(text):
    """key -> value pairs found in the SQL comments of a statement."""
    tags = {}
    for m in _COMMENT.finditer(text or ""):
        body = m.group(1) if m.group(1) is not None else m.group(2)
        for k, a, b, c in _PAIR.findall(body or ""):
            v = a or b or c
            if v and k.lower() not in tags:
                from urllib.parse import unquote
                tags[k.lower()] = unquote(v)[:80]
    return tags


def _rule_match(rule, text, schema):
    pat = (rule.get("pattern") or "").strip()
    if not pat or not rule.get("app"):
        return False
    target = (schema or "") if rule.get("field") == "schema" else (text or "")
    try:
        return re.search(pat, target, re.I) is not None
    except re.error:
        return pat.lower() in target.lower()


def classify(query_text, sample_text=None, schema=None, rules=()):
    """Returns (application, detail, how)."""
    for r in rules or ():
        if _rule_match(r, (sample_text or "") + "\n" + (query_text or ""), schema):
            return r["app"], None, "rule"
    tags = comment_tags(sample_text) or comment_tags(query_text)
    app = next((tags[k] for k in APP_KEYS if tags.get(k)), None)
    detail = next((f"{k}: {tags[k]}" for k in DETAIL_KEYS if tags.get(k)), None)
    if app:
        return app, detail, "comment"
    if detail:
        return detail.split(": ", 1)[1], None, "comment"
    if schema:
        return f"schema {schema}", None, "schema"
    return "untagged", None, "none"


def workload(server, hours=24):
    from .storage import server_options
    rules = server_options(server).get("app_rules") or []
    since = iso(utcnow() - timedelta(hours=hours))
    with db() as c:
        rows = c.execute("""
            SELECT s.qkey, s.query_text, s.sample_text, s.schema_name, w.calls, w.total_ms
            FROM query_stats s JOIN (SELECT qkey, SUM(calls) AS calls, SUM(total_ms) AS total_ms FROM query_deltas
                                     WHERE server_id=? AND collected_at>=? GROUP BY qkey) w ON w.qkey=s.qkey
            WHERE s.server_id=?""", (server["id"], since, server["id"])).fetchall()
        source = "window"
        if not rows:
            rows = c.execute("SELECT qkey, query_text, sample_text, schema_name, calls, total_ms FROM query_stats WHERE server_id=?",
                             (server["id"],)).fetchall()
            source = "totals"
    apps, total_ms = {}, 0.0
    for r in rows:
        name, detail, how = classify(r["query_text"], r["sample_text"], r["schema_name"], rules)
        a = apps.setdefault(name, {"app": name, "how": how, "calls": 0.0, "total_ms": 0.0, "patterns": 0, "details": {}, "top": []})
        a["calls"] += r["calls"] or 0
        a["total_ms"] += r["total_ms"] or 0
        a["patterns"] += 1
        if detail:
            d = a["details"].setdefault(detail, {"detail": detail, "calls": 0.0, "total_ms": 0.0})
            d["calls"] += r["calls"] or 0
            d["total_ms"] += r["total_ms"] or 0
        a["top"].append({"qkey": r["qkey"], "query_text": (r["query_text"] or "")[:500], "calls": r["calls"] or 0,
                         "total_ms": r["total_ms"] or 0})
        total_ms += r["total_ms"] or 0
    out = []
    for a in apps.values():
        a["top"] = sorted(a["top"], key=lambda q: -q["total_ms"])[:8]
        a["details"] = sorted(a["details"].values(), key=lambda d: -d["total_ms"])[:10]
        a["mean_ms"] = a["total_ms"] / a["calls"] if a["calls"] else None
        a["share_pct"] = 100.0 * a["total_ms"] / total_ms if total_ms else 0.0
        out.append(a)
    out.sort(key=lambda a: -a["total_ms"])
    tagged = sum(1 for a in out if a["how"] in ("comment", "rule"))
    return {"apps": out, "source": source, "hours": hours, "total_ms": total_ms, "tagged_apps": tagged, "rules": rules}
