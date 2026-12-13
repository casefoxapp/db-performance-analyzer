# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Checks recommendations against the server's own query planner.

PostgreSQL with hypopg: plan each supporting query with and without a hypothetical index (it
exists only in this session's memory) and compare estimated cost - the same "what-if" idea
SQL Server uses. Without hypopg, and on MySQL (which has no hypothetical indexes), the current
plan is shown as evidence: e.g. a full table scan of the table the index is for."""
import json
from ..collectors import mysql as my, postgresql as pg
from . import ddl

MAX_EXPLAINS = 80


def _walk(node, fn):
    if isinstance(node, dict):
        fn(node)
        for v in node.values():
            _walk(v, fn)
    elif isinstance(node, list):
        for v in node:
            _walk(v, fn)


def _pg_scans(plan, table):
    found = []
    _walk(plan, lambda n: found.append(n) if n.get("Relation Name") == table and "Scan" in (n.get("Node Type") or "") else None)
    return found


def _mysql_tables(plan, table):
    found = []
    _walk(plan, lambda n: found.append(n) if n.get("table_name") in (table,) and "access_type" in n else None)
    return found


def validate(engine, conn, recs, queries_by_key, analyses, schema_info):
    budget = [MAX_EXPLAINS]
    version_num = schema_info.get("version_num") or 0
    hypopg = bool(schema_info.get("hypopg"))
    for rec in recs:
        details, tried = [], 0
        for qkey in rec["query_keys"]:
            if tried >= 3 or budget[0] <= 0:
                break
            q, qa = queries_by_key.get(qkey), analyses.get(qkey)
            if not q or not qa or not qa.is_plain_select:
                continue
            tried += 1
            budget[0] -= 1
            try:
                if engine == "postgresql":
                    details.append(_validate_pg(conn, rec, q, version_num, hypopg))
                else:
                    sample = q.get("sample_text")
                    if not sample or sample.rstrip().endswith("...") or not sample.lstrip().lower().startswith(("select", "with", "(")):
                        tried -= 1
                        budget[0] += 1
                        continue
                    if engine == "sqlserver":
                        if "@" in sample:  # parameterized statement: can't be compiled on its own
                            tried -= 1
                            budget[0] += 1
                            continue
                        details.append(_validate_mssql(conn, rec, q, sample))
                    else:
                        details.append(_validate_mysql(conn, rec, q, sample))
            except Exception as e:
                details.append({"qkey": qkey, "status": "error", "message": f"{type(e).__name__}: {str(e)[:200]}"})
        rec["validation"] = _summarize(engine, hypopg, details)


def _validate_pg(conn, rec, q, version_num, hypopg):
    before, _ = pg.explain(conn, q["text"], version_num)
    out = {"qkey": q["qkey"], "cost_before": before.get("Total Cost")}
    scans = _pg_scans(before, rec["table"])
    out["plan_before"] = ", ".join(sorted({f"{s['Node Type']}" + (f" using {s['Index Name']}" if s.get("Index Name") else "")
                                           for s in scans})) or "table not scanned directly"
    if not hypopg:
        seq = [s for s in scans if s.get("Node Type") == "Seq Scan"]
        out["status"] = "evidence" if seq else "no_evidence"
        if seq:
            out["message"] = f"Current plan reads {rec['table']} with a sequential scan (estimated {seq[0].get('Plan Rows', '?')} rows out)."
        return out
    key = list(zip(rec["columns"], [c in rec.get("desc_columns", []) for c in rec["columns"]]))
    hypo_sql = ddl.hypothetical(rec["schema"], rec["table"], key, rec.get("include", []))
    after, hypo_name = pg.explain(conn, q["text"], version_num, hypo_sql)
    used = bool(hypo_name) and hypo_name in json.dumps(after)
    out.update(cost_after=after.get("Total Cost"), uses_index=used)
    if used and out["cost_before"]:
        out["improvement_pct"] = round(100 * (out["cost_before"] - out["cost_after"]) / out["cost_before"], 1)
    out["status"] = "improved" if used and out.get("improvement_pct", 0) >= 5 else "not_used" if not used else "marginal"
    return out


def _validate_mssql(conn, rec, q, sample):
    from ..collectors import sqlserver as ms
    plan = ms.explain(conn, sample)
    found = []
    _walk(plan, lambda n: found.append(n) if (n.get("Table") or "").split(".")[-1] == rec["table"] else None)
    out = {"qkey": q["qkey"], "cost_before": float(plan.get("EstimatedTotalSubtreeCost") or 0) or None}
    out["plan_before"] = ", ".join(sorted({f"{n.get('PhysicalOp')}" + (f" ({n['Index']})" if n.get("Index") else "") for n in found})) \
        or "table not in plan"
    scans = [n for n in found if n.get("PhysicalOp") in ("Table Scan", "Clustered Index Scan", "Index Scan")]
    out["status"] = "evidence" if scans else "no_evidence"
    if scans:
        out["message"] = f"Current plan reads {rec['table']} with a {scans[0]['PhysicalOp'].lower()} (estimated {scans[0].get('EstimateRows', '?')} rows)."
    return out


def _validate_mysql(conn, rec, q, sample):
    plan = my.explain(conn, sample, q.get("schema_name"))
    tables = _mysql_tables(plan, rec["table"])
    cost = None
    qb = plan.get("query_block", {})
    if isinstance(qb.get("cost_info"), dict):
        try:
            cost = float(qb["cost_info"].get("query_cost"))
        except (TypeError, ValueError):
            cost = None
    out = {"qkey": q["qkey"], "cost_before": cost}
    if not tables:
        out.update(status="no_evidence", plan_before="table not in plan")
        return out
    t = tables[0]
    access, rows, key = t.get("access_type"), t.get("rows_examined_per_scan"), t.get("key")
    out["plan_before"] = f"access={access}" + (f" key={key}" if key else "") + (f" rows/scan={rows}" if rows is not None else "")
    if access in ("ALL", "index") or (rows and rec.get("table_rows") and rows > 0.1 * rec["table_rows"]):
        out["status"] = "evidence"
        out["message"] = (f"Current plan reads {rec['table']} with " +
                          ("a full table scan" if access == "ALL" else "a full index scan" if access == "index" else f"index {key}") +
                          (f", about {rows:,} rows per execution." if isinstance(rows, (int, float)) else "."))
    else:
        out["status"] = "no_evidence"
    return out


def _summarize(engine, hypopg, details):
    if not details:
        return {"method": "none", "status": "skipped", "summary": "No query could be planned (needs a complete SELECT"
                + (" sample from MySQL 8.0.14+)." if engine == "mysql" else ")."), "details": []}
    method = "hypopg" if engine == "postgresql" and hypopg else "explain"
    statuses = [d["status"] for d in details]
    if method == "hypopg":
        imp = [d.get("improvement_pct", 0) for d in details if d["status"] == "improved"]
        if imp:
            return {"method": method, "status": "improved", "details": details,
                    "summary": f"Planner would use it for {len(imp)} of {len(details)} queries checked; estimated cost "
                               f"down {max(imp):.0f}% at best."}
        if "marginal" in statuses:
            return {"method": method, "status": "marginal", "details": details,
                    "summary": "Planner would use the index, but the estimated saving is small."}
        if "not_used" in statuses:
            return {"method": method, "status": "not_used", "details": details,
                    "summary": "Planner would not choose this index for the queries checked; treat with caution."}
    if "evidence" in statuses:
        msg = next(d.get("message") for d in details if d["status"] == "evidence")
        return {"method": method, "status": "evidence", "details": details, "summary": msg}
    if all(s == "error" for s in statuses):
        return {"method": method, "status": "error", "details": details, "summary": details[0].get("message", "EXPLAIN failed")}
    return {"method": method, "status": "no_evidence", "details": details,
            "summary": "Current plans don't show a full scan of this table for the queries checked."}
