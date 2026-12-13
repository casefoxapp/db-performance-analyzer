# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Query rewrite advisor: finds statements that an index alone can't fix (functions on columns,
leading wildcards, OFFSET paging, ORDER BY RAND(), NOT IN subqueries, SELECT * on wide tables,
huge result sets, probable N+1 loops) and suggests a rewrite or an expression/trigram index.
It works on normalized statements only and never runs anything."""
from sqlglot import exp

from .ddl import q, index_name

WIDE_TABLE_COLUMNS = 15
BIG_RESULT_ROWS = 5000
N_PLUS_ONE_CALLS = 20000
MIN_SHARE_PCT = 0.05  # ignore patterns below this share of total query time
_LIMIT = {"mysql": 64, "postgresql": 63}


def _share(qr, total):
    return 100.0 * (qr.get("weight_ms") or 0) / (total or 1)


def _expr_index(engine, version, table, note):
    """Expression index DDL for a non-sargable predicate, when the engine supports one."""
    schema, _, name = (table or "").rpartition(".")
    expr = note.get("expression")
    if not expr or not name:
        return None
    iname = index_name(name, ["expr"] + list(note.get("columns") or []), _LIMIT[engine])
    if engine == "postgresql":
        return f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {q(engine, iname)} ON {q(engine, schema)}.{q(engine, name)} (({expr}));"
    major = _mysql_version(version)
    if major and major < (8, 0, 13):
        return None
    return f"ALTER TABLE {q(engine, schema)}.{q(engine, name)} ADD INDEX {q(engine, iname)} (({expr})), ALGORITHM=INPLACE, LOCK=NONE;"


def _mysql_version(v):
    try:
        parts = str(v or "").split("-")[0].split(".")
        return tuple(int(p) for p in parts[:3])
    except ValueError:
        return None


def _trgm_index(engine, table, column):
    schema, _, name = (table or "").rpartition(".")
    if not name or not column:
        return None
    if engine == "postgresql":
        iname = index_name(name, [column, "trgm"], _LIMIT[engine])
        return ("CREATE EXTENSION IF NOT EXISTS pg_trgm;\n"
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {q(engine, iname)} ON {q(engine, schema)}.{q(engine, name)} "
                f"USING gin ({q(engine, column)} gin_trgm_ops);")
    iname = index_name(name, [column, "ft"], _LIMIT[engine])
    return (f"ALTER TABLE {q(engine, schema)}.{q(engine, name)} ADD FULLTEXT INDEX {q(engine, iname)} ({q(engine, column)});\n"
            f"-- then query with MATCH({q(engine, column)}) AGAINST (? IN BOOLEAN MODE) instead of LIKE '%...%'")


def analyze(engine, version, workload, analyses, catalog):
    total = sum(qr.get("weight_ms") or 0 for qr in workload) or 1.0
    out = []
    for qr in workload:
        qa = analyses.get(qr["qkey"])
        if not qa or not qa.ok or _share(qr, total) < MIN_SHARE_PCT:
            continue
        calls = qr.get("calls") or 0
        share = round(_share(qr, total), 2)
        base = {"qkey": qr["qkey"], "text": (qr.get("text") or "")[:2000], "calls": calls, "share_pct": share,
                "mean_ms": (qr.get("weight_ms") or 0) / calls if calls else None}
        found = []

        for n in qa.notes:
            if n["type"] == "non_sargable":
                idx = _expr_index(engine, version, n.get("table"), n)
                found.append({"kind": "function_on_column", "severity": "warning", "title": "Function wraps an indexed column",
                              "detail": n["message"], "fix": "Compare the bare column (for example a date range instead of "
                              "DATE(col) = ?), or add the expression index below so the existing condition can use it.",
                              "index_ddl": idx})
            elif n["type"] in ("leading_wildcard", "ilike"):
                found.append({"kind": n["type"], "severity": "warning",
                              "title": "Wildcard search can't use a normal index" if n["type"] == "leading_wildcard"
                              else "ILIKE can't use a normal index", "detail": n["message"],
                              "fix": "Use a trigram index (PostgreSQL) or a full-text index (MySQL) for 'contains' searches.",
                              "index_ddl": _trgm_index(engine, n.get("table"), n.get("column"))})
            elif n["type"] == "or_condition":
                found.append({"kind": "or_condition", "severity": "info", "title": "OR across different columns",
                              "detail": n["message"],
                              "fix": "Split into SELECT ... WHERE a = ? UNION ALL SELECT ... WHERE b = ? AND (a <> ? OR a IS NULL), "
                                     "with an index on each column."})

        tree = qa.tree
        if tree is not None:
            for sel in tree.find_all(exp.Select):
                offset = sel.args.get("offset")
                if offset is not None and sel.args.get("order") is not None:
                    found.append({"kind": "offset_paging", "severity": "info", "title": "OFFSET paging gets slower on every page",
                                  "detail": "The database reads and throws away every skipped row, so deep pages scan more and more.",
                                  "fix": "Use keyset paging: remember the last row's sort key and ask for "
                                         "WHERE (sort_col, id) > (?, ?) ORDER BY sort_col, id LIMIT ?."})
                order = sel.args.get("order")
                if order is not None and any(isinstance(o.this, (exp.Rand,)) or
                                             (isinstance(o.this, exp.Anonymous) and str(o.this.this).lower() in ("rand", "random"))
                                             for o in order.expressions):
                    found.append({"kind": "order_by_random", "severity": "warning", "title": "ORDER BY RAND() sorts the whole table",
                                  "detail": "Every row gets a random number and the full set is sorted just to keep a few.",
                                  "fix": "Pick random ids in the application (or WHERE id >= random value ORDER BY id LIMIT n), "
                                         "or use TABLESAMPLE on PostgreSQL."})
            for node in tree.find_all(exp.Not):
                inner = node.this
                if isinstance(inner, exp.In) and inner.args.get("query") is not None:
                    found.append({"kind": "not_in_subquery", "severity": "info", "title": "NOT IN (subquery)",
                                  "detail": "NOT IN returns no rows if the subquery yields a NULL, and it often plans worse "
                                            "than an anti-join.",
                                  "fix": "Rewrite as WHERE NOT EXISTS (SELECT 1 FROM ... WHERE inner.col = outer.col)."})
                    break
            for u in qa.usages:
                t = catalog.tables.get((u.schema.lower(), u.table.lower()))
                ncols = len(t.get("columns", [])) if t else 0
                if u.star and not u.is_write and qa.is_plain_select and ncols >= WIDE_TABLE_COLUMNS:
                    found.append({"kind": "select_star", "severity": "info", "title": f"SELECT * on a {ncols}-column table",
                                  "detail": f"{u.table} has {ncols} columns; reading all of them costs I/O and network and "
                                            f"prevents covering indexes.",
                                  "fix": "List only the columns the application uses."})
                    break
            if isinstance(tree, exp.Select) and not tree.args.get("where") and not tree.args.get("group") \
                    and any(isinstance(p, exp.Count) or (isinstance(p, exp.Alias) and isinstance(p.this, exp.Count))
                            for p in tree.expressions) and len(qa.usages) == 1:
                u = qa.usages[0]
                t = catalog.tables.get((u.schema.lower(), u.table.lower()))
                if t and (t.get("rows") or 0) > 1_000_000:
                    found.append({"kind": "count_all", "severity": "info", "title": "COUNT(*) over a large table",
                                  "detail": f"Counts all ~{t['rows']:,} rows of {u.table} each time.",
                                  "fix": "If an estimate is enough, read the table statistics (pg_class.reltuples / "
                                         "information_schema.TABLES.TABLE_ROWS) or keep a counter table."})

        ret = qr.get("rows_returned")
        if calls and ret is not None and ret / calls >= BIG_RESULT_ROWS and qa.is_plain_select:
            found.append({"kind": "big_result", "severity": "warning",
                          "title": f"Returns about {int(ret / calls):,} rows per call",
                          "detail": "Large result sets cost memory and network time on both sides.",
                          "fix": "Filter or aggregate in SQL, add LIMIT with paging, or stream the rows."})
        mean = base["mean_ms"]
        if calls >= N_PLUS_ONE_CALLS and mean is not None and mean < 2 and ret is not None and ret <= calls * 1.5 \
                and qa.is_plain_select and len(qa.usages) == 1 and qa.usages[0].eq and not qa.usages[0].range:
            found.append({"kind": "n_plus_one", "severity": "info", "title": f"Called {int(calls):,} times: possible N+1 loop",
                          "detail": "A fast single-row lookup that runs this often usually comes from a loop in the "
                                    "application, one query per item.",
                          "fix": f"Fetch the rows in one query with WHERE {qa.usages[0].eq[0]} IN (...) or a JOIN, "
                                 "or cache the results."})

        seen = set()
        for f in found:
            if f["kind"] in seen:
                continue
            seen.add(f["kind"])
            out.append({**base, **f})
    sev = {"warning": 0, "info": 1}
    out.sort(key=lambda r: (sev.get(r["severity"], 2), -r["share_pct"]))
    return out[:60]
