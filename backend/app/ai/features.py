# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""AI features. Every prompt is built from data the app already collected. Query text is sent
only in normalized form (literals replaced by placeholders), never sample statements with real
values, and only when 'Send query text to AI' is on. Nothing the AI returns is executed."""
import json
import re
import statistics
from datetime import timedelta
from ..storage import db, iso, utcnow
from ..health import METRICS, detect_query_regressions
from .. import service
from .client import chat_json, config, AIError

SYSTEM = ("You are a senior database reliability engineer and performance expert for MySQL and PostgreSQL. "
          "You are given monitoring data collected by a performance analyzer. Be concrete and specific to the data; "
          "never invent tables, columns, metrics or numbers that are not in the data; say when evidence is weak. "
          "Never recommend running anything automatically; DDL must be safe for production (online / CONCURRENTLY) "
          "and come with a rollback. Answer with a single JSON object only, in exactly the requested shape.")

_STR = re.compile(r"'(?:[^'\\]|\\.|'')*'")
_NUM = re.compile(r"(?<![\w$.])-?\d+(?:\.\d+)?(?![\w.])")


def scrub(text, limit=1500):
    """Belt and braces: strip any literal that survived normalization."""
    if not text:
        return ""
    s = _NUM.sub("?", _STR.sub("?", text))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] + (" ..." if len(s) > limit else "")


def tables_brief(catalog_data, keys=None, limit=40):
    out = []
    tables = catalog_data.get("tables", []) if catalog_data else []
    if keys is not None:
        wanted = {k.lower() for k in keys}
        tables = [t for t in tables if f"{t['schema']}.{t['name']}".lower() in wanted]
    for t in sorted(tables, key=lambda t: -(t.get("rows") or 0))[:limit]:
        out.append({
            "table": f"{t['schema']}.{t['name']}", "rows": t.get("rows"),
            "size_mb": round(((t.get("data_bytes") or 0) + (t.get("index_bytes") or 0)) / 1048576, 1),
            "columns": [{"name": c["name"], "type": c["type"], **({"ndv": round(c["ndv"])} if c.get("ndv") else {})}
                        for c in t.get("columns", [])[:60]],
            "indexes": [_index_brief(i) for i in t.get("indexes", [])],
            **({"writes": t["stats"]["writes"]} if (t.get("stats") or {}).get("writes") is not None else {}),
            **({"no_primary_key": True} if t.get("has_pk") is False else {}),
        })
    return out


def _index_brief(i):
    """Everything known about one existing index: key and covering columns, flags, size and usage."""
    out = {"name": i["name"], "columns": i["columns"]}
    if i.get("include"):
        out["include"] = i["include"]
    for flag in ("primary", "unique", "clustered", "partial", "expression"):
        if i.get(flag):
            out[flag] = True
    if i.get("constraint") and not i.get("primary"):
        out["backs_constraint"] = True  # can't simply be dropped
    method = (i.get("method") or "btree").lower()
    if method not in ("btree", "nonclustered", "clustered"):
        out["method"] = method
    if i.get("visible") is False:
        out["invisible_or_disabled"] = True
    if i.get("valid") is False:
        out["invalid"] = True
    if i.get("size_bytes"):
        out["size_mb"] = round(i["size_bytes"] / 1048576, 1)
    if i.get("scans") is not None:
        out["reads"] = round(i["scans"])
    if i.get("writes") is not None:
        out["writes"] = round(i["writes"])
    if i.get("definition") and (i.get("partial") or i.get("expression")):
        out["definition"] = scrub(i["definition"], 300)  # partial predicate / expression, literals removed
    return out


def queries_brief(workload, send_text, limit=40):
    out = []
    for i, q in enumerate(workload[:limit]):
        calls = q.get("calls") or 0
        item = {"id": f"q{i + 1}", "calls": round(calls), "total_ms": round(q.get("weight_ms") or q.get("total_ms") or 0),
                "mean_ms": round((q.get("total_ms") or 0) / calls, 2) if calls else None}
        if q.get("rows_examined") is not None and calls:
            item["rows_examined_per_call"] = round(q["rows_examined"] / calls, 1)
        if q.get("rows_returned") is not None and calls:
            item["rows_returned_per_call"] = round(q["rows_returned"] / calls, 1)
        if send_text:
            item["sql"] = scrub(q.get("text"))
        out.append(item)
    return out


# ---------------------------------------------------------------- index review

INDEX_SYSTEM = (
    "You are a senior database performance engineer reviewing index suggestions for {engine}. You are precise and "
    "conservative: a wrong index costs the customer write speed and disk forever, so when evidence is weak you say "
    "so and suggest nothing. You use ONLY the tables, columns, indexes and queries in the DATA. You never invent "
    "a table, column, index, query id or number. Nothing you return is run automatically; a person reads it, and "
    "every column you propose is checked by software against the queries you cite: anything that fails is thrown "
    "away. Answer with one JSON object only, exactly in the requested shape, no markdown.")

INDEX_RULES = """STRICT RULES (a suggestion that breaks any rule is discarded):
1. Evidence: every KEY column of an index must appear, for that table, in the "filters", "joins", "ranges",
   "order_by" or "group_by" of at least one query you list in "queries". A column that is only in "reads" can be
   an INCLUDE / covering column, never a key column. A column no cited query uses must not appear at all.
2. Never put columns into one composite index because they are used by DIFFERENT queries on different columns.
   A composite index helps only the queries that use its leading columns together. Two unrelated access paths
   need two indexes (or one is not worth it).
3. Column order: equality ("filters" / "joins") columns first, then at most ONE "ranges" column, OR the
   "order_by" / "group_by" columns in the query's own order. Nothing a query filters by equality may come after
   a range column.
4. Covering columns: only when ALL columns the query reads from that table fit (at most 5) and the query does
   not use select_star. Never a partial covering list.
5. Existing indexes: each table lists its indexes with key columns, INCLUDE, flags, size_mb, reads and writes.
   Don't suggest an index whose leading columns match an existing usable index (not invisible_or_disabled, not
   invalid, not partial unless the query matches its definition) or a heuristic recommendation. Prefer widening
   one existing non-unique index over adding an overlapping one, and say which index it replaces. An index
   with reads 0 and many writes is a cost, not a reason to add more.
6. Worth it: only for queries with a meaningful share of total_ms on tables with real row counts. Skip tiny
   tables, write statements, and columns with very few distinct values (low ndv) as the only key column.
7. Verdicts on heuristic_recommendations: "agree" if it follows the rules, "reject" with a reason if it is not
   worth it, "modify" ONLY to fix order or covering columns using columns from that recommendation's own
   queries. Give a verdict for every heuristic recommendation.
8. "evidence" must name, per column, the query id and the role it plays there, e.g. "customer_id: filter q3".
9. If nothing qualifies, return empty lists. Fewer, correct suggestions are better than many."""


def review_indexes(engine, version, catalog_data, workload, recs, cleanup, analyses=None):
    cfg = config()
    if not cfg:
        raise AIError("AI is not configured.")
    from ..advisors import column_check
    analyses = analyses or {}
    top = workload[:40]
    ids = {q["qkey"]: f"q{i + 1}" for i, q in enumerate(top)}
    table_keys = {f"{r['schema']}.{r['table']}" for r in recs}
    for q in top:  # _tables: tables each query touches, filled in by the advisor
        for t in q.get("_tables", []):
            table_keys.add(t)
    queries = queries_brief(top, cfg["send_query_text"])
    for item, q in zip(queries, top):
        uses = column_check.brief(analyses.get(q["qkey"]))
        if uses:
            item["uses"] = uses  # column names and roles only; no values
        elif q["qkey"] in analyses:
            item["uses"] = "could not be parsed: don't base suggestions on this query"
    payload = {
        "engine": engine, "version": version,
        "tables": tables_brief(catalog_data, table_keys, limit=40),
        "top_queries": queries,
        "heuristic_recommendations": [
            {"id": r["id"], "table": f"{r['schema']}.{r['table']}", "columns": r["columns"], "include": r.get("include", []),
             "replaces_index": r.get("replaces_index"), "workload_share_pct": r["workload_share_pct"],
             "queries": [ids[k] for k in r["query_keys"] if k in ids][:8],
             "validation": (r.get("validation") or {}).get("summary")} for r in recs[:20]],
        "index_cleanup_candidates": [{"table": f"{c['schema']}.{c['table']}", "index": c["index"], "type": c["type"],
                                      "detail": c["detail"]} for c in cleanup[:20]],
    }
    ask = """Review the index recommendations for this workload.
Each query in "top_queries" has "uses": for every table it touches, which columns it filters on by equality
("filters"), joins on ("joins"), compares as a range ("ranges"), sorts by ("order_by"), groups by ("group_by")
and reads ("reads"). This was extracted by a SQL parser and is authoritative. Base every suggestion on it.

Return JSON:
{"summary": "2-4 sentences: the most important indexing changes and why",
 "reviews": [{"id": "<heuristic recommendation id>", "verdict": "agree|modify|reject", "comment": "why, citing query ids",
              "columns": ["only if verdict=modify: corrected key columns in order"], "include": ["only if modify"]}],
 "additional": [{"table": "schema.table", "columns": ["key columns in order"], "include": ["covering columns, or empty"],
                 "queries": ["q1"], "evidence": ["customer_id: filter q1", "created_at: order_by q1"],
                 "reason": "what the index lets those queries do, in one or two sentences"}],
 "query_rewrites": [{"query": "q3", "problem": "...", "suggestion": "concrete rewrite advice"}],
 "cleanup_comments": [{"index": "name from index_cleanup_candidates", "comment": "keep / safe to drop / test first, and why"}],
 "warnings": ["anything risky about these changes"]}

""" + INDEX_RULES + """
At most 8 additional indexes.

DATA:
""" + json.dumps(payload, default=str)
    system = INDEX_SYSTEM.format(engine={"mysql": "MySQL", "postgresql": "PostgreSQL", "sqlserver": "SQL Server"}.get(engine, engine))
    return chat_json("index_review", system, ask, cfg, temperature=0), ids


# ---------------------------------------------------------------- health context

def metric_summary(server_id, engine):
    now = utcnow()
    with db() as c:
        rows = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                         (server_id, iso(now - timedelta(days=7)))).fetchall()
    recent_cut, day_cut = iso(now - timedelta(minutes=15)), iso(now - timedelta(hours=24))
    series, recent, hourly = {}, {}, {}
    for r in rows:
        m = json.loads(r["metrics"])
        for k, v in m.items():
            if not isinstance(v, (int, float)):
                continue
            series.setdefault(k, []).append(v)
            if r["collected_at"] >= recent_cut:
                recent.setdefault(k, []).append(v)
            if r["collected_at"] >= day_cut:
                hourly.setdefault(k, {}).setdefault(r["collected_at"][:13], []).append(v)
    out = {}
    for k, vals in series.items():
        if k not in METRICS or (METRICS[k][3] and engine not in METRICS[k][3]):
            continue
        s = sorted(vals)
        out[k] = {"label": METRICS[k][0], "unit": METRICS[k][1],
                  "last_15m": round(statistics.fmean(recent[k]), 3) if recent.get(k) else None,
                  "median_7d": round(statistics.median(s), 3), "p95_7d": round(s[int(0.95 * (len(s) - 1))], 3),
                  "last_24h_hourly": [round(statistics.fmean(v), 3) for _, v in sorted(hourly.get(k, {}).items())]}
    return out, len(rows)


def _recent_changes(server_id):
    try:
        from ..tracking import changes
        return changes(server_id, 7)[:30]
    except Exception:
        return []


def server_context(server_id, include_queries=True):
    server = service.get_server(server_id)
    cfg = config() or {}
    send_text = cfg.get("send_query_text", True)
    engine = server["db_type"]
    metrics, samples = metric_summary(server_id, engine)
    since = iso(utcnow() - timedelta(hours=24))
    with db() as c:
        anomalies = [dict(r) for r in c.execute(
            "SELECT severity, title, detail, first_seen, last_seen, resolved_at FROM anomalies WHERE server_id=? "
            "AND (resolved_at IS NULL OR resolved_at>=?) ORDER BY id DESC LIMIT 30", (server_id, since))]
        top = [dict(r) for r in c.execute("""
            SELECT s.qkey, s.query_text AS text, SUM(d.calls) AS calls, SUM(d.total_ms) AS total_ms,
                   SUM(d.rows_examined) AS rows_examined, SUM(d.rows_returned) AS rows_returned
            FROM query_deltas d JOIN query_stats s ON s.server_id=d.server_id AND s.qkey=d.qkey
            WHERE d.server_id=? AND d.collected_at>=? GROUP BY s.qkey ORDER BY SUM(d.total_ms) DESC LIMIT 15""",
                                                  (server_id, since))] if include_queries else []
        run = c.execute("SELECT result FROM advisor_runs WHERE server_id=? AND status='done' ORDER BY id DESC LIMIT 1",
                        (server_id,)).fetchone()
    schema = service.latest_schema(server_id) or {}
    regressions = detect_query_regressions(server_id)
    advice = json.loads(run["result"]) if run else None
    big = sorted(schema.get("tables", []), key=lambda t: -((t.get("data_bytes") or 0) + (t.get("index_bytes") or 0)))[:12]
    return {
        "server": {"name": server["name"], "engine": engine, "version": server.get("server_version"),
                   "environment": server.get("environment"), "collect_interval_sec": server.get("collect_interval_sec")},
        "health_samples_7d": samples,
        "metrics": metrics,
        "anomalies_24h": anomalies,
        "query_regressions": [{**{k: v for k, v in r.items() if k not in ("qkey", "query_text")},
                               **({"sql": scrub(r["query_text"], 600)} if send_text else {})} for r in regressions[:10]],
        "top_queries_24h": [{"calls": round(q["calls"] or 0), "total_ms": round(q["total_ms"] or 0),
                             "mean_ms": round((q["total_ms"] or 0) / q["calls"], 2) if q["calls"] else None,
                             **({"rows_examined_per_call": round((q["rows_examined"] or 0) / q["calls"], 1)}
                                if q.get("rows_examined") is not None and q["calls"] else {}),
                             **({"sql": scrub(q["text"], 800)} if send_text else {})} for q in top],
        "configuration": schema.get("config", {}),
        "largest_tables": [{"table": f"{t['schema']}.{t['name']}", "rows": t.get("rows"),
                            "size_mb": round(((t.get("data_bytes") or 0) + (t.get("index_bytes") or 0)) / 1048576, 1),
                            "indexes": len(t.get("indexes", [])),
                            **{k: v for k, v in (t.get("stats") or {}).items() if k in ("n_dead_tup", "seq_scan", "idx_scan",
                                                                                         "last_autovacuum", "full_scan_rows_read")}}
                           for t in big],
        "schema_changes_7d": [{k: r[k] for k in ("detected_at", "kind", "table_name", "object_name", "detail")}
                              for r in _recent_changes(server_id)],
        "index_advice": None if not advice else {
            "summary": advice.get("summary"),
            "top": [{"ddl": r["ddl"], "share_pct": r["workload_share_pct"]} for r in advice.get("recommendations", [])[:5]]},
    }


def diagnose(server_id):
    ctx = server_context(server_id)
    ask = """Diagnose this database server. Compare the last 15 minutes and last 24 hours against its own 7-day baseline
(median, p95), look at anomalies, lock waits/timeouts, deadlocks, connections, cache hit ratio, replication lag,
query regressions and configuration. Say whether it is behaving as usual.
Return JSON:
{"status": "healthy|degraded|critical", "headline": "one sentence",
 "findings": [{"severity": "critical|warning|info", "title": "...", "evidence": "numbers from the data",
               "likely_cause": "...", "recommendation": "what to do", "sql": "optional diagnostic or fix SQL"}],
 "config_suggestions": [{"parameter": "...", "current": "...", "suggested": "...", "reason": "..."}],
 "next_steps": ["ordered, concrete"]}
Only include configuration suggestions that the data supports.

DATA:
""" + json.dumps(ctx, default=str)
    return chat_json("diagnosis", SYSTEM, ask)


def ask(server_id, question, history=None):
    ctx = server_context(server_id)
    convo = "".join(f"\n{h['role'].upper()}: {h['content'][:2000]}" for h in (history or [])[-6:])
    prompt = ("Answer the user's question about this database server using the monitoring data. Use Markdown inside the "
              "answer (short paragraphs, bullet lists, SQL in fenced code blocks). If the data can't answer it, say what "
              "to collect or run.\nReturn JSON: {\"answer\": \"markdown\", \"follow_ups\": [\"up to 3 short suggested questions\"]}"
              f"\n\nDATA:\n{json.dumps(ctx, default=str)}\n\nEARLIER CONVERSATION:{convo or ' (none)'}\n\nQUESTION: {question[:4000]}")
    return chat_json("ask", SYSTEM, prompt)


def review_config(server_id, advice):
    """Second opinion on the configuration findings, using settings and the server's own history."""
    cfg = config()
    if not cfg:
        raise AIError("AI is not configured. Add an API key in Settings.")
    payload = {"engine": advice["engine"], "settings": advice["settings"],
               "rule_findings": [{k: f[k] for k in ("key", "severity", "title", "reason", "current", "recommended")}
                                 for f in advice["findings"]],
               "context": server_context(server_id)}
    prompt = """Review this database server's configuration against its observed behaviour.
Comment on each rule finding (agree / adjust / disagree) and add up to 5 other setting changes ONLY if the data supports them.
Never assume the server's RAM: when a value depends on RAM, express it as a share of RAM.
Return JSON: {"summary": "2-4 sentences", "reviews": [{"key": "setting", "verdict": "agree|adjust|disagree", "comment": "..."}],
 "additional": [{"setting": "name", "current": "...", "recommended": "...", "reason": "...", "risk": "low|medium|high"}]}

DATA:
""" + json.dumps(payload, default=str)
    return chat_json("config_review", SYSTEM, prompt, cfg)


def explain_query(server_id, qkey, plan=None):
    cfg = config()
    if not cfg:
        raise AIError("AI is not configured.")
    if not cfg.get("send_query_text", True):
        raise AIError("Explaining a query needs 'Send query text to AI' turned on in Settings.")
    server = service.get_server(server_id)
    with db() as c:
        q = c.execute("SELECT * FROM query_stats WHERE server_id=? AND qkey=?", (server_id, qkey)).fetchone()
    if not q:
        raise AIError("Query not found.")
    from ..advisors.catalog import Catalog
    from ..advisors.sql_analysis import analyze
    schema = service.latest_schema(server_id) or {"tables": []}
    qa = analyze(q["query_text"], server["db_type"], Catalog(schema, server["db_type"]), q["schema_name"])
    calls = q["calls"] or 0
    payload = {
        "engine": server["db_type"], "version": server.get("server_version"), "sql": scrub(q["query_text"], 6000),
        "stats": {"calls": calls, "total_ms": q["total_ms"], "mean_ms": (q["total_ms"] or 0) / calls if calls else None,
                  "rows_examined_per_call": (q["rows_examined"] / calls) if q["rows_examined"] is not None and calls else None,
                  "rows_returned_per_call": (q["rows_returned"] / calls) if q["rows_returned"] is not None and calls else None,
                  "no_index_used_count": q["no_index_used"]},
        "tables": tables_brief(schema, {u.key for u in qa.usages}),
        "plan": plan,
        "analyzer_notes": [n["message"] for n in qa.notes],
    }
    prompt = """Explain this query's performance for a developer.
Return JSON: {"summary": "what it does and why it is slow or fine", "problems": ["..."],
 "rewrite": "optional improved SQL keeping placeholders, or null", "indexes": ["CREATE INDEX ... statements, only if helpful"],
 "notes": ["anything else worth knowing"]}

DATA:
""" + json.dumps(payload, default=str)
    return chat_json("explain_query", SYSTEM, prompt, cfg)
