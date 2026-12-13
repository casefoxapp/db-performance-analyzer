# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
from app.advisors.sql_analysis import analyze, prepare_sql, statement_kind, normalize, fingerprint


def usage(qa, table):
    return next(u for u in qa.usages if u.table == table)


def test_mysql_digest_equality_and_range(shop):
    qa = analyze("SELECT `id` , `total` FROM `orders` WHERE `customer_id` = ? AND `created_at` >= ? ORDER BY `created_at` DESC LIMIT ?",
                 "mysql", shop, "shop")
    assert qa.ok, qa.error
    u = usage(qa, "orders")
    assert u.eq == ["customer_id"]
    assert u.range == ["created_at"]
    assert u.order == [("created_at", True)]
    assert {"id", "total", "customer_id", "created_at"} <= u.columns
    assert qa.has_limit and qa.is_plain_select


def test_in_ellipsis_and_is_null(shop):
    qa = analyze("SELECT * FROM `orders` WHERE `status` IN (...) AND `notes` IS NULL", "mysql", shop, "shop")
    assert qa.ok, qa.error
    u = usage(qa, "orders")
    assert set(u.eq) == {"status", "notes"}
    assert u.star


def test_join_aliases(shop):
    qa = analyze("SELECT o.id, c.email FROM orders o JOIN customers c ON c.id = o.customer_id WHERE c.country = ?",
                 "mysql", shop, "shop")
    o, c = usage(qa, "orders"), usage(qa, "customers")
    assert o.eq_kind["customer_id"] == {"join"}
    assert c.eq_kind["country"] == {"eq"}
    assert "join" in c.eq_kind["id"]


def test_unqualified_column_resolved_by_schema(shop):
    qa = analyze("SELECT o.id FROM orders o JOIN order_items i ON i.order_id = o.id WHERE sku = ?", "mysql", shop, "shop")
    assert usage(qa, "order_items").eq_kind["sku"] == {"eq"}


def test_subquery_scopes(shop):
    qa = analyze("SELECT id FROM customers WHERE id IN (SELECT customer_id FROM orders WHERE status = ? AND created_at > ?)",
                 "mysql", shop, "shop")
    o = usage(qa, "orders")
    assert o.eq == ["status"] and o.range == ["created_at"]


def test_non_sargable_and_leading_wildcard(shop):
    qa = analyze("SELECT id FROM customers WHERE LOWER(email) = 'x' AND name LIKE '%smith'", "mysql", shop, "shop")
    types = {n["type"] for n in qa.notes}
    assert {"non_sargable", "leading_wildcard"} <= types
    assert usage(qa, "customers").eq == []


def test_or_same_column_becomes_in(shop):
    qa = analyze("SELECT id FROM orders WHERE status = ? OR status = ?", "mysql", shop, "shop")
    assert usage(qa, "orders").eq == ["status"]


def test_update_and_delete(shop):
    qa = analyze("UPDATE orders SET status = ? WHERE customer_id = ? AND created_at < ?", "mysql", shop, "shop")
    u = usage(qa, "orders")
    assert u.eq == ["customer_id"] and u.range == ["created_at"] and u.is_write
    assert qa.write_table == "shop.orders"
    qa = analyze("DELETE FROM order_items WHERE order_id = ?", "mysql", shop, "shop")
    assert usage(qa, "order_items").eq == ["order_id"]


def test_postgres_params(shop):
    from app.advisors.catalog import Catalog
    pg = Catalog({"tables": [dict(t, schema="public") for t in shop.data["tables"]]}, "postgresql")
    qa = analyze("SELECT id FROM orders WHERE customer_id = $1 AND created_at BETWEEN $2 AND $3", "postgresql", pg)
    u = usage(qa, "orders")
    assert u.eq == ["customer_id"] and u.range == ["created_at"]


def test_cte_is_not_a_table(shop):
    qa = analyze("WITH recent AS (SELECT * FROM orders WHERE created_at > ?) SELECT * FROM recent WHERE status = ?",
                 "mysql", shop, "shop")
    assert qa.ok
    assert all(u.table == "orders" for u in qa.usages)


def test_truncated_and_other():
    assert prepare_sql("SELECT a FROM t WHERE b = ? AND c ...", "mysql")[1] == "truncated"
    assert statement_kind("SHOW TABLES") == "other"
    assert statement_kind("  /* x */ WITH a AS (SELECT 1) SELECT * FROM a") == "select"


def test_normalize_groups_literals():
    a = normalize("SELECT * FROM t WHERE id = 5 AND name = 'bob'", "mysql")
    b = normalize("SELECT * FROM t WHERE id = 77 AND name = 'alice'", "mysql")
    assert fingerprint(a) == fingerprint(b)
