# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import json
from datetime import timedelta

from app.advisors import config_advisor, query_rewrites
from app.advisors.sql_analysis import analyze
from app import tracking
from app.storage import db, init_db, iso, utcnow


def test_parse_units():
    assert config_advisor.parse_bytes("128MB") == 128 * 1024 ** 2
    assert config_advisor.parse_bytes("8kB") == 8192
    assert config_advisor.parse_bytes("4G") == 4 * 1024 ** 3
    assert config_advisor.parse_ms("5min") == 300000
    assert config_advisor.parse_ms("-1") == -1
    assert config_advisor.human(256 * 1024 ** 2, "mysql") == "256M"
    assert config_advisor.human(4 * 1024 ** 3, "postgresql") == "4GB"


def test_mysql_config_findings():
    v = {"innodb_buffer_pool_size": str(128 * 1024 ** 2), "tmp_table_size": str(16 * 1024 ** 2),
         "max_heap_table_size": str(16 * 1024 ** 2), "max_connections": "151", "slow_query_log": "OFF",
         "performance_schema_max_digest_length": "1024"}
    w = {"samples": 100, "deltas": {"tmp_tables": 1000, "tmp_disk": 600}, "avg": {"cache_hit_pct": 93.0},
         "latest": {"max_used_connections": 150}}
    keys = {f["key"]: f for f in config_advisor.mysql_findings(v, w, 10 * 1024 ** 3)}
    assert keys["innodb_buffer_pool_size"]["severity"] == "critical"
    assert "SET PERSIST" in keys["innodb_buffer_pool_size"]["sql"]
    assert "tmp_table_size" in keys and "max_connections" in keys and "slow_query_log" in keys
    assert keys["performance_schema_max_digest_length"]["restart"]


def test_postgres_config_findings():
    v = {"shared_buffers": "128MB", "work_mem": "4MB", "max_wal_size": "1GB", "autovacuum": "on",
         "random_page_cost": "4", "idle_in_transaction_session_timeout": "0", "track_io_timing": "off"}
    w = {"samples": 100, "deltas": {"tmp_disk": 500, "temp_bytes": 5e9, "checkpoints_req": 30, "checkpoints_timed": 20},
         "avg": {"cache_hit_pct": 97}, "latest": {"idle_in_txn": 3}}
    keys = {f["key"] for f in config_advisor.postgres_findings(v, w, 20 * 1024 ** 3, [])}
    assert {"shared_buffers", "work_mem", "max_wal_size", "random_page_cost", "idle_in_transaction_session_timeout",
            "track_io_timing"} <= keys


def _wl(shop, items):
    workload, analyses = [], {}
    for i, (sql, extra) in enumerate(items):
        qr = {"qkey": f"q{i}", "text": sql, "calls": 100, "weight_ms": 1000, "rows_returned": 100, **extra}
        workload.append(qr)
        analyses[qr["qkey"]] = analyze(sql, "mysql", shop, "shop")
    return workload, analyses


def test_rewrites(shop):
    workload, analyses = _wl(shop, [
        ("SELECT id FROM customers WHERE LOWER(email) = ?", {}),
        ("SELECT id FROM customers WHERE name LIKE '%smith'", {}),
        ("SELECT id FROM orders ORDER BY created_at LIMIT ? OFFSET ?", {}),
        ("SELECT id FROM orders ORDER BY RAND() LIMIT ?", {}),
        ("SELECT id FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)", {}),
        ("SELECT * FROM orders WHERE customer_id = ?", {"calls": 50000, "weight_ms": 20000, "rows_returned": 50000}),
    ])
    out = query_rewrites.analyze("mysql", "8.0.36", workload, analyses, shop)
    kinds = {r["kind"] for r in out}
    assert {"function_on_column", "leading_wildcard", "offset_paging", "order_by_random", "not_in_subquery", "n_plus_one"} <= kinds
    fn = next(r for r in out if r["kind"] == "function_on_column")
    assert "ADD INDEX" in fn["index_ddl"] and "LOWER(EMAIL)" in fn["index_ddl"].upper().replace("`", "")
    ft = next(r for r in out if r["kind"] == "leading_wildcard")
    assert "FULLTEXT" in ft["index_ddl"]


def _snap(indexes, cols=("id", "a")):
    return {"collected_at": iso(), "schemas": ["s"], "tables": [
        {"schema": "s", "name": "t", "rows": 10, "data_bytes": 1000, "index_bytes": 100,
         "columns": [{"name": c, "type": "int"} for c in cols],
         "indexes": [{"name": n, "columns": c, "primary": n == "PRIMARY"} for n, c in indexes]}]}


def test_schema_diff():
    prev = _snap([("PRIMARY", ["id"])])
    cur = _snap([("PRIMARY", ["id"]), ("ix_a", ["a"])], cols=("id", "a", "b"))
    kinds = {(c["kind"], c["object"]) for c in tracking.diff(prev, cur)}
    assert ("index_added", "ix_a") in kinds and ("column_added", "b") in kinds
    other = dict(cur, schemas=["s", "x"])  # a newly monitored schema must not look like added tables
    other["tables"] = cur["tables"] + [{"schema": "x", "name": "new", "columns": [], "indexes": []}]
    assert not any(c["table"] == "new" for c in tracking.diff(cur, other))


def test_impact_and_compare():
    init_db()
    now = utcnow()
    with db() as c:
        sid = c.execute("INSERT INTO servers(name,db_type,host,port,username,encrypted_password) VALUES('t','mysql','h',1,'u','x')").lastrowid
        c.execute("INSERT INTO query_stats(server_id,qkey,query_text) VALUES(?,?,?)", (sid, "k1", "SELECT * FROM t WHERE a = ?"))
        for h in range(48, 2, -1):  # before: 10 ms per call, after: 1 ms per call
            at = now - timedelta(hours=h)
            per = 10.0 if h > 24 else 1.0
            c.execute("INSERT INTO query_deltas(server_id,qkey,collected_at,calls,total_ms) VALUES(?,?,?,?,?)",
                      (sid, "k1", iso(at), 100, 100 * per))
    prev = dict(_snap([("PRIMARY", ["id"])]), collected_at=iso(now - timedelta(hours=24, minutes=30)))
    cur = dict(_snap([("PRIMARY", ["id"]), ("ix_a", ["a"])]), collected_at=iso(now - timedelta(hours=24)))
    tracking.record_snapshot(sid, prev, cur)
    items = tracking.impact(sid)
    assert items and items[0]["index"] == "ix_a" and items[0]["status"] == "improved"
    assert round(items[0]["change_pct"]) == -90
    res = tracking.compare(sid, iso(now - timedelta(hours=48)), iso(now - timedelta(hours=24)),
                           iso(now - timedelta(hours=24)), iso(now))
    assert res["queries"][0]["kind"] == "faster"
    assert tracking.changes(sid)[0]["kind"] == "index_added"
