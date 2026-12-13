# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Index suggestions may only use columns their supporting queries actually use."""
import re

from app.advisors import candidates, column_check, index_advisor
from app.advisors.sql_analysis import analyze

MIX = [
    "SELECT id, total FROM orders WHERE customer_id = ? AND created_at > ?",
    "SELECT * FROM orders WHERE status = ? ORDER BY created_at DESC LIMIT ?",
    "SELECT o.id, c.name FROM orders o JOIN customers c ON c.id = o.customer_id WHERE c.email = ?",
    "SELECT sku, qty FROM order_items WHERE order_id = ?",
    "SELECT * FROM order_items WHERE order_id = ? AND sku = ?",
    "SELECT country, COUNT(*) FROM customers WHERE name LIKE ? GROUP BY country",
    "SELECT id FROM customers WHERE country = ? AND name = ?",
    "SELECT total FROM orders WHERE customer_id = ? ORDER BY created_at",
]


def _setup(shop, sqls):
    workload, analyses = [], {}
    for i, sql in enumerate(sqls):
        q = {"qkey": f"k{i}", "text": sql, "calls": 100, "total_ms": 1000 - i, "weight_ms": 1000 - i,
             "rows_examined": 1_000_000, "rows_returned": 100, "no_index_used": 1, "no_good_index_used": 0}
        workload.append(q)
        analyses[q["qkey"]] = analyze(sql, "mysql", shop, "shop")
    return workload, analyses


def test_every_suggested_column_is_in_a_supporting_query(shop):
    workload, analyses = _setup(shop, MIX)
    recs = candidates.build("mysql", workload, analyses, shop, sum(q["weight_ms"] for q in workload))
    assert recs
    text = {q["qkey"]: q["text"].lower() for q in workload}
    for r in recs:
        problems, _, _ = column_check.check(r["schema"], r["table"], r["columns"], r["include"], r["query_keys"], analyses)
        assert problems == [], (r["columns"], problems)
        for col in r["columns"] + r["include"]:
            assert any(re.search(rf"\b{col}\b", text[k]) for k in r["query_keys"]), (col, r["columns"])


def test_merged_covering_columns_are_all_or_nothing(shop, monkeypatch):
    monkeypatch.setattr(candidates, "MAX_INCLUDE", 2)
    orders = shop.tables[("shop", "orders")]
    wide = candidates.Candidate(orders, ["customer_id"], [], {"total"})
    other = candidates.Candidate(orders, ["customer_id"], [], {"status", "created_at"})
    wide.absorb(other)
    assert wide.include == {"total"}  # status + created_at don't both fit: none added, not just one
    fits = candidates.Candidate(orders, ["customer_id"], [], {"status"})
    wide.absorb(fits)
    assert wide.include == {"total", "status"}


def test_ai_gets_full_index_information(shop):
    from app.ai.features import tables_brief
    data = {"tables": [dict(t) for t in shop.tables.values()]}
    data["tables"][0]["indexes"] = data["tables"][0]["indexes"] + [
        {"name": "ix_old", "columns": ["status"], "include": [], "unique": False, "primary": False, "partial": True,
         "expression": False, "method": "btree", "scans": 0, "writes": 5000, "size_bytes": 3 * 1048576,
         "visible": False, "definition": "CREATE INDEX ix_old ON orders (status) WHERE status = 'paid' AND total > 100"}]
    brief = tables_brief(data)
    ix = next(i for t in brief for i in t["indexes"] if i["name"] == "ix_old")
    assert ix["partial"] and ix["invisible_or_disabled"] and ix["size_mb"] == 3.0 and ix["reads"] == 0 and ix["writes"] == 5000
    assert "'paid'" not in ix["definition"] and "100" not in ix["definition"]
    pk = next(i for t in brief for i in t["indexes"] if i["name"] == "PRIMARY")
    assert pk["primary"] and pk["unique"]


def test_check_rejects_columns_from_unrelated_queries(shop):
    _, analyses = _setup(shop, ["SELECT id FROM orders WHERE customer_id = ?", "SELECT id FROM orders WHERE status = ?"])
    # One composite over two different access paths: each column is used, but never together...
    problems, _, _ = column_check.check("shop", "orders", ["customer_id", "total"], [], ["k0", "k1"], analyses)
    assert any("total" in p for p in problems)  # ...and total is used by neither
    problems, _, _ = column_check.check("shop", "orders", ["created_at"], [], ["k0"], analyses)
    assert problems and "no supporting query uses it" in problems[0]


def test_check_rejects_read_only_key_and_range_first(shop):
    _, analyses = _setup(shop, ["SELECT total FROM orders WHERE customer_id = ? AND created_at > ?"])
    problems, _, _ = column_check.check("shop", "orders", ["customer_id", "total"], [], ["k0"], analyses)
    assert problems and "only read" in problems[0]
    problems, _, _ = column_check.check("shop", "orders", ["created_at", "customer_id"], [], ["k0"], analyses)
    assert problems and "before the range column created_at" in problems[0]
    problems, keep, inc = column_check.check("shop", "orders", ["customer_id", "created_at"], ["total", "notes"], ["k0"], analyses)
    assert keep == ["customer_id", "created_at"] and inc == ["total"] and "notes" in problems[0]


def test_ai_suggestions_are_checked_against_cited_queries(shop, monkeypatch):
    workload, analyses = _setup(shop, ["SELECT total FROM orders WHERE customer_id = ? AND created_at > ?",
                                       "SELECT sku FROM order_items WHERE order_id = ?"])
    recs = candidates.build("mysql", workload, analyses, shop, 2000)
    for i, r in enumerate(recs):
        r["id"] = f"r{i + 1}"
    orders_rec = next(r for r in recs if r["table"] == "orders")
    ids = {"k0": "q1", "k1": "q2"}
    answer = {
        "summary": "ok",
        "reviews": [{"id": orders_rec["id"], "verdict": "modify", "columns": ["created_at", "customer_id"], "comment": "x"}],
        "additional": [
            {"table": "shop.orders", "columns": ["status", "customer_id"], "queries": ["q1"]},   # status unused
            {"table": "shop.orders", "columns": ["customer_id"], "queries": []},                # no evidence
            {"table": "shop.orders", "columns": ["discount"], "queries": ["q1"]},              # no such column
            {"table": "shop.order_items", "columns": ["order_id"], "include": ["sku"], "queries": ["q2"]},  # duplicate of rules
        ],
    }
    import app.ai.features as features
    monkeypatch.setattr(features, "review_indexes", lambda *a, **k: (answer, ids))
    info = index_advisor._ai_review("mysql", {"version": "8.0"}, shop, workload, recs, [], [],
                                    {q["qkey"]: q for q in workload}, analyses, None)
    assert info["used"] and info["added"] == 0
    reasons = " | ".join(d["reason"] for d in info["discarded"])
    assert "status" in reasons and "no supporting query was cited" in reasons and "doesn't exist" in reasons
    assert "before the range column" in reasons  # the bad "modify" was caught too
    assert not orders_rec.get("ai_alternative") and orders_rec.get("ai_verdict") is None
    assert all(r["source"] != "ai" for r in recs)
