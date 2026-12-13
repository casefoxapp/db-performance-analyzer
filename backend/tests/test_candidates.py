# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
from app.advisors import candidates
from app.advisors.sql_analysis import analyze


def build(shop, queries):
    workload, analyses = [], {}
    for i, (sql, ms) in enumerate(queries):
        q = {"qkey": f"q{i}", "text": sql, "calls": 100, "total_ms": ms, "weight_ms": ms, "rows_examined": 1_000_000,
             "rows_returned": 100, "no_index_used": 1, "no_good_index_used": 0}
        workload.append(q)
        analyses[q["qkey"]] = analyze(sql, "mysql", shop, "shop")
    total = sum(q["weight_ms"] for q in workload)
    return candidates.build("mysql", workload, analyses, shop, total)


def test_equality_then_range(shop):
    recs = build(shop, [("SELECT id FROM orders WHERE customer_id = ? AND created_at > ?", 1000)])
    assert len(recs) == 1
    r = recs[0]
    assert r["columns"][:2] == ["customer_id", "created_at"]
    assert "CREATE INDEX" in r["ddl"] and "ALGORITHM=INPLACE" in r["ddl"]
    assert r["impact"] == "high"


def test_served_by_existing_index(shop):
    recs = build(shop, [("SELECT id FROM customers WHERE country = ?", 1000)])
    assert recs == []


def test_unique_lookup_needs_nothing(shop):
    recs = build(shop, [("SELECT * FROM orders WHERE id = ?", 1000)])
    assert recs == []


def test_small_tables_ignored(shop):
    assert build(shop, [("SELECT * FROM tiny WHERE code = ?", 1000)]) == []


def test_low_selectivity_alone_skipped(shop):
    assert build(shop, [("SELECT * FROM orders WHERE status = ?", 1000)]) == []


def test_merge_prefix_candidates(shop):
    recs = build(shop, [
        ("SELECT * FROM order_items WHERE order_id = ?", 500),
        ("SELECT * FROM order_items WHERE order_id = ? AND sku = ?", 300),
    ])
    assert len(recs) == 1
    r = recs[0]
    assert r["columns"][0] == "order_id" and "sku" in r["columns"]
    assert len(r["query_keys"]) == 2


def test_extend_existing_non_unique_index(shop):
    recs = build(shop, [("SELECT id FROM customers WHERE country = ? AND name = ?", 1000)])
    assert recs and recs[0]["type"] == "replace" and recs[0]["replaces_index"] == "ix_country"
    assert recs[0]["columns"][:2] == ["country", "name"]  # still serves queries on country alone


def test_text_columns_not_in_key(shop):
    recs = build(shop, [("SELECT id FROM orders WHERE notes = ? AND customer_id = ?", 1000)])
    assert recs and "notes" not in recs[0]["columns"]


def test_served_by_ignores_order_within_equality():
    idx = {"columns": ["b", "a", "c"], "method": "btree"}
    assert candidates.served_by(idx, ["a", "b"], [("c", False)])
    assert not candidates.served_by(idx, ["a", "c"], [])
