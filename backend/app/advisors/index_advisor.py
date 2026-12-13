# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Index Advisor: runs as a background job and stores its result in advisor_runs.

Pipeline: workload (query deltas over a window, plus imported logs) -> SQL analysis per query
-> candidate indexes -> skip what existing indexes already serve -> merge overlaps -> score by
share of workload time -> validate with the planner (hypopg what-if on PostgreSQL, EXPLAIN
evidence on MySQL) -> optional AI review, whose own suggestions are checked against the real
schema and validated the same way. The app never creates or drops indexes itself."""
import json
import logging
from datetime import timedelta
from ..storage import db, iso, utcnow
from .. import service
from ..collectors.connections import connect
from .catalog import Catalog
from .sql_analysis import analyze, normalize, fingerprint
from . import candidates as cand_mod, index_health, validation, ddl, query_rewrites, column_check

log = logging.getLogger("dpa.advisor")


def load_workload(server_id, engine, days=7):
    since = iso(utcnow() - timedelta(days=days))
    with db() as c:
        has_deltas = c.execute("SELECT 1 FROM query_deltas WHERE server_id=? AND collected_at>=? LIMIT 1",
                               (server_id, since)).fetchone() is not None
        rows = c.execute("""
            SELECT s.*, w.calls AS w_calls, w.total_ms AS w_ms, w.rows_examined AS w_ex, w.rows_returned AS w_ret,
                   w.no_index_used AS w_ni
            FROM query_stats s LEFT JOIN (
                SELECT qkey, SUM(calls) AS calls, SUM(total_ms) AS total_ms, SUM(rows_examined) AS rows_examined,
                       SUM(rows_returned) AS rows_returned, SUM(no_index_used) AS no_index_used
                FROM query_deltas WHERE server_id=? AND collected_at>=? GROUP BY qkey) w ON w.qkey = s.qkey
            WHERE s.server_id=?""", (server_id, since, server_id)).fetchall()
        logs = c.execute("SELECT query_text, total_ms, rows_examined, rows_returned FROM workload_snapshots "
                         "WHERE server_id=? AND source='log_import' ORDER BY id DESC LIMIT 50000", (server_id,)).fetchall()
    out = []
    for r in rows:
        if has_deltas:
            if not r["w_calls"]:
                continue  # didn't run during the window
            calls, total, ex, ret, ni = r["w_calls"], r["w_ms"], r["w_ex"], r["w_ret"], r["w_ni"]
        else:  # only one collection so far: use totals since the server's statistics were reset
            calls, total, ex, ret, ni = r["calls"], r["total_ms"], r["rows_examined"], r["rows_returned"], r["no_index_used"]
        out.append({"qkey": r["qkey"], "text": r["query_text"], "sample_text": r["sample_text"], "schema_name": r["schema_name"],
                    "calls": calls or 0, "total_ms": total or 0, "weight_ms": total or 0, "rows_examined": ex,
                    "rows_returned": ret, "no_index_used": ni, "no_good_index_used": r["no_good_index_used"], "source": "live"})
    grouped = {}
    for r in logs:
        text = r["query_text"] or ""
        norm = normalize(text, engine)
        key = "log:" + fingerprint(norm)
        g = grouped.setdefault(key, {"qkey": key, "text": norm, "sample_text": text, "schema_name": None, "calls": 0,
                                     "total_ms": 0.0, "rows_examined": 0.0, "rows_returned": 0.0, "no_index_used": None,
                                     "no_good_index_used": None, "source": "log_import"})
        g["calls"] += 1
        g["total_ms"] += r["total_ms"] or 0
        g["rows_examined"] += r["rows_examined"] or 0
        g["rows_returned"] += r["rows_returned"] or 0
    for g in grouped.values():
        g["weight_ms"] = g["total_ms"]
        if engine == "postgresql":
            g["rows_examined"] = None
        out.append(g)
    out.sort(key=lambda q: -(q["weight_ms"] or 0))
    return out


def start_run(server_id, use_ai=False, scheduler=None):
    """Start a run in the background unless one is already running. Returns the run id."""
    from ..scheduler import scheduler as default_scheduler
    sch = scheduler or default_scheduler
    with db() as c:
        running = c.execute("SELECT id FROM advisor_runs WHERE server_id=? AND status='running' AND created_at>=?",
                            (server_id, iso(utcnow() - timedelta(minutes=30)))).fetchone()
        if running:
            return running["id"]
        run_id = c.execute("INSERT INTO advisor_runs(server_id,created_at,status,use_ai) VALUES(?,?,?,?)",
                           (server_id, iso(), "running", 1 if use_ai else 0)).lastrowid
    if not sch.submit(_run, f"advise-{server_id}", run_id, server_id, use_ai):
        with db() as c:
            c.execute("UPDATE advisor_runs SET status='error', error='Another analysis is already running', finished_at=? WHERE id=?",
                      (iso(), run_id))
    return run_id


def _run(run_id, server_id, use_ai):
    try:
        result = build_advice(server_id, use_ai)
        with db() as c:
            c.execute("UPDATE advisor_runs SET status='done', finished_at=?, result=? WHERE id=?",
                      (iso(), json.dumps(result, default=str), run_id))
    except Exception as e:
        log.exception("advisor run failed")
        with db() as c:
            c.execute("UPDATE advisor_runs SET status='error', finished_at=?, error=? WHERE id=?",
                      (iso(), f"{type(e).__name__}: {e}"[:1000], run_id))


def build_advice(server_id, use_ai=False, window_days=7):
    server = service.get_server(server_id)
    engine = server["db_type"]
    schema_data = service.latest_schema(server_id)
    if schema_data is None:
        schema_data = service.refresh_schema(server)
    catalog = Catalog(schema_data, engine)
    workload = load_workload(server_id, engine, window_days)
    total_weight = sum(q["weight_ms"] or 0 for q in workload) or 1.0

    analyses, skipped, notes = {}, {}, []
    for q in workload:
        qa = analyze(q["text"], engine, catalog, q.get("schema_name") or server.get("database_name"))
        analyses[q["qkey"]] = qa
        if not qa.ok:
            skipped[qa.error] = skipped.get(qa.error, 0) + 1
            continue
        q["_tables"] = sorted({u.key for u in qa.usages})
        for n in qa.notes:
            if q["weight_ms"] >= total_weight * 0.001:
                notes.append({**n, "qkey": q["qkey"]})

    recs = cand_mod.build(engine, workload, analyses, catalog, total_weight)
    recs = _evidence_net(recs, analyses)
    if engine == "sqlserver":
        recs += _dmv_recs(schema_data, catalog, recs)
    try:
        rewrites = query_rewrites.analyze(engine, schema_data.get("version"), workload, analyses, catalog)
    except Exception:
        log.exception("rewrite advisor failed")
        rewrites = []
    cleanup_items = index_health.cleanup(engine, schema_data)
    insight_items = index_health.insights(engine, schema_data, notes)
    queries_by_key = {q["qkey"]: q for q in workload}
    for i, r in enumerate(recs):
        r["id"] = f"r{i + 1}"

    capabilities = {"hypopg": schema_data.get("hypopg"), "version": schema_data.get("version"),
                    "explain": False, "explain_error": None}
    ai_info = {"used": False, "summary": None, "error": None}
    try:
        with connect(server) as conn:
            validation.validate(engine, conn, recs, queries_by_key, analyses, schema_data)
            capabilities["explain"] = True
            if use_ai:
                ai_info = _ai_review(engine, schema_data, catalog, workload, recs, cleanup_items, insight_items,
                                     queries_by_key, analyses, conn)
    except Exception as e:
        capabilities["explain_error"] = f"{type(e).__name__}: {e}"[:300]
        if use_ai and not ai_info["used"]:
            ai_info = _ai_review(engine, schema_data, catalog, workload, recs, cleanup_items, insight_items,
                                 queries_by_key, analyses, None)

    for r in recs:
        r["queries"] = [_query_view(queries_by_key[k], r["query_how"].get(k)) for k in r["query_keys"][:10] if k in queries_by_key]
        r.pop("_eq", None)
        r.pop("_tail", None)
        r.pop("_engine", None)
        r.setdefault("validation", {"method": "none", "status": "skipped", "summary": "Not validated.", "details": []})
    order = {"high": 0, "medium": 1, "low": 2}
    recs.sort(key=lambda r: (r["validation"].get("status") == "not_used", order[r["impact"]], -r["weight_ms"]))

    parsed = sum(1 for qa in analyses.values() if qa.ok)
    summary = (f"{len(recs)} index suggestion(s) from {parsed} of {len(workload)} query patterns; "
               f"{len(cleanup_items)} existing index(es) to review.")
    return {
        "status": "ok", "engine": engine, "generated_at": iso(), "window_days": window_days, "summary": summary,
        "workload": {"patterns": len(workload), "parsed": parsed, "skipped": skipped, "total_ms": total_weight,
                     "schema_collected_at": schema_data.get("collected_at")},
        "recommendations": recs, "index_cleanup": cleanup_items, "insights": insight_items, "rewrites": rewrites,
        "capabilities": capabilities, "ai": ai_info,
    }


def _evidence_net(recs, analyses):
    """Last check on rule-based suggestions: every column must be used by a supporting query.
    The rules should never fail it; if one does, its stray columns are removed (or the
    suggestion dropped) rather than shown."""
    out = []
    for r in recs:
        problems, keep, inc = column_check.check(r["schema"], r["table"], r["columns"], r.get("include"),
                                                 r["query_keys"], analyses)
        if not problems:
            out.append(r)
            continue
        log.warning("advisor: %s.%s (%s): %s", r["schema"], r["table"], ", ".join(r["columns"]), "; ".join(problems))
        if keep and keep == r["columns"][:len(keep)] and not any("must come before" in p for p in problems):
            if keep != r["columns"]:
                continue  # key changed: the reasons and DDL no longer describe it, drop it
            r["include"] = inc
            r["ddl"], r["rollback_ddl"], r["name"] = ddl.create_index(
                r["_engine"], r["schema"], r["table"],
                [(c, c in r.get("desc_columns", [])) for c in r["columns"]], inc)
            r["reasons"] = [x for x in r["reasons"] if not x.startswith(("INCLUDE ", "Trailing columns "))]
            out.append(r)
    return out


def _dmv_recs(schema_data, catalog, recs):
    """SQL Server's missing-index DMVs, merged in when the workload analysis didn't already
    suggest the same leading columns. Equality columns first, then inequality, then INCLUDE."""
    out = []
    items = schema_data.get("missing_indexes") or []
    best = max((m["avg_cost"] * m["impact_pct"] * m["seeks"] for m in items), default=0) or 1
    for m in items[:20]:
        t = catalog.resolve(m["table"], m["schema"])
        if not t:
            continue
        cols = _known_columns(t, m["equality"] + m["inequality"])
        if not cols:
            continue
        if any(r["table"] == t["name"] and r["columns"][:len(cols)] == cols for r in recs + out):
            continue
        if any(cand_mod.served_by(i, cols, []) for i in t.get("indexes", [])):
            continue
        inc = _known_columns(t, m["include"]) or []
        create_sql, rollback_sql, iname = ddl.create_index("sqlserver", t["schema"], t["name"], [(c, False) for c in cols], inc)
        score = m["avg_cost"] * m["impact_pct"] * m["seeks"] / best
        out.append({"id": f"dmv{len(out) + 1}", "type": "create", "source": "sqlserver", "schema": t["schema"], "table": t["name"],
                    "name": iname, "columns": cols, "desc_columns": [], "include": inc, "ddl": create_sql,
                    "rollback_ddl": rollback_sql, "replaces_index": None, "weight_ms": 0, "workload_share_pct": 0,
                    "impact": "high" if score >= 0.3 else "medium" if score >= 0.05 else "low",
                    "query_keys": [], "query_how": {}, "table_rows": t.get("rows"), "table_indexes": len(t.get("indexes", [])),
                    "reasons": [f"SQL Server's missing-index statistics: {m['seeks']:,.0f} seeks/scans would have used it, "
                                f"estimated {m['impact_pct']:.0f}% cheaper (average query cost {m['avg_cost']:.2f})."],
                    "warnings": ["Missing-index suggestions ignore existing similar indexes and column order subtleties; "
                                 "compare with the table's indexes before creating it."]})
    return out


def _query_view(q, how):
    calls = q.get("calls") or 0
    return {"qkey": q["qkey"], "text": (q.get("text") or "")[:2000], "calls": calls, "total_ms": q.get("weight_ms"),
            "mean_ms": (q.get("weight_ms") or 0) / calls if calls else None, "how": how, "source": q.get("source")}


def _ai_review(engine, schema_data, catalog, workload, recs, cleanup_items, insight_items, queries_by_key, analyses, conn):
    """AI second opinion. Nothing it says is trusted as is: every column it proposes must exist,
    must be used by the queries it cites in the right way (column_check), and must not repeat an
    existing index or suggestion. What fails is dropped and listed with the reason."""
    from ..ai.features import review_indexes
    try:
        res, ids = review_indexes(engine, schema_data.get("version"), schema_data, workload, recs, cleanup_items, analyses)
        if not isinstance(res, dict):
            raise ValueError("unexpected AI response")
    except Exception as e:
        return {"used": False, "summary": None, "error": str(e)}
    by_id = {r["id"]: r for r in recs}
    rev_ids = {v: k for k, v in ids.items()}
    discarded = []

    def drop(table, cols, why):
        discarded.append({"table": table, "columns": [str(c) for c in cols or []], "reason": why})

    for rv in res.get("reviews", []) or []:
        r = by_id.get(rv.get("id"))
        if not r or rv.get("verdict") not in ("agree", "modify", "reject"):
            continue
        r["ai_verdict"] = rv.get("verdict")
        r["ai_comment"] = str(rv.get("comment") or "")[:600] or None
        if rv.get("verdict") == "modify" and rv.get("columns"):
            t = catalog.tables.get((r["schema"].lower(), r["table"].lower()))
            cols = _known_columns(t, rv["columns"])
            if not cols:
                drop(f"{r['schema']}.{r['table']}", rv["columns"], "AI named a column that doesn't exist in the table")
                r["ai_verdict"] = None
                continue
            inc = _known_columns(t, rv.get("include") or []) or []
            problems, _, inc = column_check.check(r["schema"], r["table"], cols, inc, r["query_keys"], analyses)
            if problems:
                drop(f"{r['schema']}.{r['table']}", cols, "AI's alternative failed the query check: " + "; ".join(problems))
                r["ai_verdict"] = None
                r["ai_comment"] = None
                continue
            if cols != r["columns"] or sorted(inc) != sorted(r.get("include") or []):
                r["ai_alternative"] = ddl.create_index(engine, r["schema"], r["table"], [(c, False) for c in cols], inc)[0]
                if r["source"] == "heuristic":
                    r["source"] = "heuristic+ai"
        elif rv.get("verdict") == "agree" and r["source"] == "heuristic":
            r["source"] = "heuristic+ai"
    added = []
    total = sum(q["weight_ms"] or 0 for q in workload) or 1
    for a in (res.get("additional") or [])[:8]:
        tname = str(a.get("table") or "")
        raw_cols = a.get("columns") or []
        schema, _, name = tname.rpartition(".")
        t = catalog.resolve(name, schema or None)
        if not t:
            drop(tname, raw_cols, "table not found in the schema")
            continue
        cols = _known_columns(t, raw_cols)
        if not cols:
            drop(tname, raw_cols, "a column doesn't exist in the table")
            continue
        qkeys = [rev_ids[x] for x in (a.get("queries") or []) if x in rev_ids]
        if not qkeys:
            drop(tname, cols, "no supporting query was cited")
            continue
        inc = _known_columns(t, a.get("include") or []) or []
        problems, _, inc = column_check.check(t["schema"], t["name"], cols, inc, qkeys, analyses)
        if problems:
            drop(tname, cols, "; ".join(problems))
            continue
        if any(cand_mod.served_by(i, cols, []) for i in t.get("indexes", [])):
            drop(tname, cols, "an existing index already starts with these columns")
            continue
        if any(r["table"] == t["name"] and r["schema"] == t["schema"] and r["columns"][:len(cols)] == cols
               for r in recs + added):
            continue  # same as a suggestion already listed
        create_sql, rollback_sql, iname = ddl.create_index(engine, t["schema"], t["name"], [(c, False) for c in cols], inc)
        weight = sum(queries_by_key[k]["weight_ms"] or 0 for k in qkeys)
        share = 100.0 * weight / total
        how = {}
        for k in qkeys:
            qa = analyses.get(k)
            u = next((u for u in (qa.usages if qa else []) if u.schema.lower() == t["schema"].lower()
                      and u.table.lower() == t["name"].lower()), None)
            if u:
                how[k] = u.describe()
        rec = {"id": f"ai{len(added) + 1}", "type": "create", "source": "ai", "schema": t["schema"], "table": t["name"],
               "name": iname, "columns": cols, "desc_columns": [], "include": inc, "ddl": create_sql,
               "rollback_ddl": rollback_sql, "replaces_index": None, "weight_ms": weight,
               "workload_share_pct": round(share, 2), "impact": "high" if share >= 10 else "medium" if share >= 2 else "low",
               "query_keys": qkeys, "query_how": how, "table_rows": t.get("rows"), "table_indexes": len(t.get("indexes", [])),
               "reasons": [str(a.get("reason") or "Suggested by AI review.")[:600]], "warnings": [],
               "ai_comment": "Suggested by AI; every column was checked against the queries it cites."}
        added.append(rec)
    if added and conn is not None:
        validation.validate(engine, conn, added, queries_by_key, analyses, schema_data)
    recs.extend(added)
    for rw in res.get("query_rewrites", []) or []:
        if rw.get("query") not in rev_ids:
            continue
        insight_items.insert(0, {"severity": "info", "title": f"AI: rewrite suggestion for {rw.get('query')}",
                                 "detail": f"{rw.get('problem', '')} {rw.get('suggestion', '')}".strip(),
                                 "query_key": rev_ids.get(rw.get("query")), "source": "ai"})
    known = {c["index"] for c in cleanup_items}
    comments = {c.get("index"): c.get("comment") for c in res.get("cleanup_comments", []) or [] if c.get("index") in known}
    for c in cleanup_items:
        if comments.get(c["index"]):
            c["ai_comment"] = comments[c["index"]]
    if discarded:
        log.info("advisor: discarded %d AI suggestion(s): %s", len(discarded), discarded)
    return {"used": True, "summary": res.get("summary"), "warnings": res.get("warnings") or [], "error": None,
            "added": len(added), "discarded": discarded}


def _known_columns(table, cols):
    if not table:
        return None
    out = []
    for c in cols:
        col = Catalog.column(table, str(c))
        if not col:
            return None
        out.append(col["name"])
    return out


def mark_interrupted():
    with db() as c:
        c.execute("UPDATE advisor_runs SET status='error', error='Interrupted by restart' WHERE status='running'")
        c.execute("UPDATE ai_reports SET status='error', error='Interrupted by restart' WHERE status='running'")


def analyze_workload(server_type, workload_rows):
    """Kept for compatibility with v0.1 callers."""
    return [{"status": "moved", "message": "Use POST /api/servers/{id}/advisor/run."}]
