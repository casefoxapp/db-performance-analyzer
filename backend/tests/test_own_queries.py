# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import pytest
from app.collectors.own_queries import is_own_query
from app.collectors.log_import import parse_mysql_slow_log

OWN = [
    "EXPLAIN FORMAT = JSON SELECT * FROM `orders` WHERE `customer_id` = ?",
    "SHOW GLOBAL STATUS",
    "SHOW GRANTS",
    "SET SESSION TRANSACTION READ ONLY",
    "SELECT @@version, @@hostname",
    "SELECT VERSION ( ) AS `v`",
    "SELECT `SCHEMA_NAME` , `DIGEST` FROM `performance_schema` . `events_statements_summary_by_digest` WHERE `DIGEST` IS NOT NULL",
    "SELECT TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES WHERE TABLE_SCHEMA = ?",
    "SELECT * FROM sys.schema_unused_indexes",
    "SELECT s.queryid::text AS digest FROM pg_stat_statements s WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())",
    "SELECT name, current_setting(name) AS value FROM pg_settings WHERE name = ANY($1)",
    "SELECT current_setting($1) AS v",
    "SELECT * FROM hypopg_create_index($1)",
    "SELECT c.relname, pg_total_relation_size(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace",
    "/* dpa */ SHOW VARIABLES",
    "PREPARE dpa_plan AS SELECT * FROM orders WHERE id = $1",
    "SELECT ?",
    "SELECT 1",
]
CUSTOMER = [
    "SELECT `id` , `total` FROM `orders` WHERE `customer_id` = ? ORDER BY `created_at` DESC LIMIT ?",
    "UPDATE customers SET email = $1 WHERE id = $2",
    "INSERT INTO `order_items` ( `order_id` , `sku` ) VALUES (...)",
    "SELECT o.id FROM orders o JOIN customers c ON c.id = o.customer_id WHERE c.country = $1",
    "SELECT * FROM system_settings WHERE key = ?",       # 'system' isn't 'sys.'
    "SELECT * FROM shop.mysqlusers WHERE id = ?",        # not the mysql schema
    "SELECT settings FROM pg_users_backup WHERE id = $1",  # app table that merely starts with pg_
    "DELETE FROM sessions WHERE expires_at < $1",
]


@pytest.mark.parametrize("sql", OWN)
def test_own_queries_detected(sql):
    assert is_own_query(sql)


@pytest.mark.parametrize("sql", CUSTOMER)
def test_customer_queries_kept(sql):
    assert not is_own_query(sql)


def test_empty():
    assert not is_own_query(None) and not is_own_query("")


def test_slow_log_user():
    log = ("# Time: 2026-12-12T10:00:00\n# User@Host: dpa_monitor[dpa_monitor] @ [10.0.0.5]\n"
           "# Query_time: 2.0  Lock_time: 0.0 Rows_sent: 1  Rows_examined: 100\nSELECT * FROM orders WHERE id = 5;\n"
           "# Time: 2026-12-12T10:00:01\n# User@Host: shop[shop] @ [10.0.0.9]\n"
           "# Query_time: 3.0  Lock_time: 0.0 Rows_sent: 1  Rows_examined: 900\nSELECT * FROM orders WHERE email = 'a';\n")
    recs = parse_mysql_slow_log(log)
    assert [r["user"] for r in recs] == ["dpa_monitor", "shop"]


def test_purge_removes_stored_own_queries(tmp_path, monkeypatch):
    from app import storage, service
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "t.sqlite3")
    storage.init_db()
    with storage.db() as c:
        c.execute("INSERT INTO servers(id,name,db_type,host,port,username,encrypted_password) VALUES(1,'s','mysql','h',3306,'u','x')")
        for k, q in (("a", "SHOW GLOBAL STATUS"), ("b", "SELECT * FROM orders WHERE id = ?")):
            c.execute("INSERT INTO query_stats(server_id,qkey,query_text,calls,total_ms) VALUES(1,?,?,1,1)", (k, q))
            c.execute("INSERT INTO query_deltas(server_id,qkey,collected_at,calls,total_ms) VALUES(1,?,'2026-12-12T00:00:00',1,1)", (k,))
    assert service.purge_own_queries() == 1
    with storage.db() as c:
        assert [r[0] for r in c.execute("SELECT qkey FROM query_stats")] == ["b"]
        assert [r[0] for r in c.execute("SELECT qkey FROM query_deltas")] == ["b"]
