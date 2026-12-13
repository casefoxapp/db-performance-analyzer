# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Existing indexes worth reviewing (unused, redundant) and schema-level findings."""
from . import ddl
from .candidates import _plain


def _btree_plain(i):
    return (i.get("method") or "btree") == "btree" and not i.get("partial") and not i.get("expression")


def cleanup(engine, catalog_data):
    out = []
    age = catalog_data.get("stats_age_days")
    for t in catalog_data.get("tables", []):
        idxs = t.get("indexes", [])
        redundant_names = set()
        for a in idxs:
            if not _btree_plain(a) or a.get("primary") or a.get("unique") or a.get("constraint"):
                continue
            a_cols = [_plain(c) for c in a["columns"]]
            for b in idxs:
                if b is a or not _btree_plain(b):
                    continue
                b_cols = [_plain(c) for c in b["columns"]]
                same = a_cols == b_cols
                if b_cols[:len(a_cols)] == a_cols and (len(b_cols) > len(a_cols) or (same and (b.get("unique") or b["name"] < a["name"]))):
                    if set(_plain(c) for c in a.get("include", [])) <= set(b_cols) | set(_plain(c) for c in b.get("include", [])):
                        redundant_names.add(a["name"])
                        test, drop, rollback = ddl.drop_index(engine, t["schema"], t["name"], a)
                        out.append({"type": "drop_redundant", "schema": t["schema"], "table": t["name"], "index": a["name"],
                                    "columns": a["columns"], "size_bytes": a.get("size_bytes"), "covered_by": b["name"],
                                    "detail": f"{'Same columns as' if same else 'Leading columns of'} {b['name']} ({', '.join(b['columns'])}), "
                                              f"which serves the same lookups.",
                                    "test_sql": test, "ddl": drop, "rollback_ddl": rollback, "confidence": "high"})
                        break
        for a in idxs:
            if a["name"] in redundant_names or a.get("primary") or a.get("unique") or a.get("constraint"):
                continue
            if a.get("scans") is None or a["scans"] > 0:
                continue
            if engine == "postgresql" and any({c.lower() for c in fk["columns"]} == {_plain(c) for c in a["columns"][:len(fk["columns"])]}
                                              for fk in t.get("foreign_keys", [])):
                continue  # supports a foreign key: unused for reads, but speeds deletes on the parent table
            confidence = "high" if age and age >= 30 else "medium" if age and age >= 7 else "low"
            test, drop, rollback = ddl.drop_index(engine, t["schema"], t["name"], a)
            days = f"{age:.0f} days" if age else "an unknown period"
            out.append({"type": "drop_unused", "schema": t["schema"], "table": t["name"], "index": a["name"],
                        "columns": a["columns"], "size_bytes": a.get("size_bytes"), "covered_by": None,
                        "detail": f"No reads recorded in {days} of statistics. Check replicas and monthly or yearly jobs "
                                  f"before removing it: statistics are per server.",
                        "test_sql": test, "ddl": drop, "rollback_ddl": rollback, "confidence": confidence})
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda x: (order[x["confidence"]], -(x.get("size_bytes") or 0)))
    return out[:50]


def insights(engine, catalog_data, analyses_notes):
    out = []
    for t in catalog_data.get("tables", []):
        rows = t.get("rows") or 0
        st = t.get("stats") or {}
        if not t.get("has_pk") and t.get("engine") not in ("matview", "partitioned") and rows >= 1000:
            out.append({"severity": "warning", "title": f"{t['schema']}.{t['name']} has no primary key",
                        "detail": "Tables without a primary key are slow to replicate and hard to update row by row." +
                                  (" InnoDB then uses a hidden 6-byte row id as the clustered index." if engine == "mysql" else ""),
                        "table": f"{t['schema']}.{t['name']}"})
        if engine == "postgresql":
            for fk in t.get("foreign_keys", []):
                cols = [c.lower() for c in fk["columns"]]
                covered = any([_plain(c) for c in i["columns"][:len(cols)]] and
                              set(_plain(c) for c in i["columns"][:len(cols)]) == set(cols) for i in t.get("indexes", []))
                if not covered and rows >= 10_000:
                    sql = ddl.create_index("postgresql", t["schema"], t["name"], [(c, False) for c in fk["columns"]])[0]
                    out.append({"severity": "info", "title": f"Foreign key {fk['name']} has no supporting index",
                                "detail": f"Deleting or updating parent rows scans all {rows:,} rows of {t['name']} for "
                                          f"({', '.join(fk['columns'])}). If the parent rows change, consider: {sql}",
                                "table": f"{t['schema']}.{t['name']}"})
            dead, live = st.get("n_dead_tup") or 0, st.get("n_live_tup") or 0
            if dead > 100_000 and dead > 0.2 * max(live, 1):
                out.append({"severity": "warning", "title": f"{t['name']} has {dead:,.0f} dead rows",
                            "detail": f"{100 * dead / max(live + dead, 1):.0f}% of the table is dead rows; last autovacuum: "
                                      f"{st.get('last_autovacuum') or 'never'}. Check for long-open transactions and autovacuum settings.",
                            "table": f"{t['schema']}.{t['name']}"})
            seq, seq_rows = st.get("seq_scan") or 0, st.get("seq_tup_read") or 0
            if rows >= 100_000 and seq >= 1000 and seq_rows / max(seq, 1) > 0.5 * rows:
                out.append({"severity": "info", "title": f"Frequent full scans of {t['name']}",
                            "detail": f"{seq:,.0f} sequential scans reading {seq_rows:,.0f} rows in total "
                                      f"(index scans: {st.get('idx_scan') or 0:,.0f}).",
                            "table": f"{t['schema']}.{t['name']}"})
        elif engine == "mysql":
            full = st.get("full_scan_rows_read") or 0
            if rows >= 100_000 and full > 100 * rows:
                out.append({"severity": "info", "title": f"Frequent full scans of {t['name']}",
                            "detail": f"About {full:,.0f} rows have been read from {t['name']} without an index "
                                      f"(~{full / max(rows, 1):,.0f} full passes).",
                            "table": f"{t['schema']}.{t['name']}"})
    seen = set()
    for n in analyses_notes:
        key = (n["type"], n.get("table"), n["message"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"severity": "info", "title": {"non_sargable": "Function on an indexed column",
                                                  "leading_wildcard": "LIKE with a leading wildcard",
                                                  "or_condition": "OR across columns",
                                                  "ilike": "Case-insensitive search"}.get(n["type"], n["type"]),
                    "detail": n["message"], "table": n.get("table"), "query_key": n.get("qkey")})
    return out[:100]
