# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
from app.health import compute_metrics
from app.advisors import index_health


def test_rates_and_ratios():
    prev = {"ops": 1000, "cache_reads": 10, "cache_requests": 1000, "lock_waits": 5, "lock_wait_ms": 100, "uptime_sec": 100,
            "commits": 100, "rollbacks": 0, "connections": 10, "max_connections": 100}
    cur = {"ops": 1600, "cache_reads": 20, "cache_requests": 2000, "lock_waits": 7, "lock_wait_ms": 300, "uptime_sec": 160,
           "commits": 190, "rollbacks": 10, "connections": 20, "max_connections": 100}
    m = compute_metrics(prev, cur, 60, {"calls": 100, "total_ms": 250})
    assert m["throughput"] == 10
    assert round(m["cache_hit_pct"], 1) == 99.0
    assert m["lock_waits_per_min"] == 2
    assert m["avg_lock_wait_ms"] == 100
    assert m["rollback_pct"] == 10
    assert m["connection_pct"] == 20
    assert m["avg_query_ms"] == 2.5


def test_restart_skips_rates():
    m = compute_metrics({"ops": 1000, "uptime_sec": 5000}, {"ops": 10, "uptime_sec": 30, "connections": 3}, 60)
    assert "throughput" not in m and m["connections"] == 3


def test_redundant_and_unused_indexes():
    data = {"stats_age_days": 40, "tables": [{
        "schema": "s", "name": "t", "rows": 10_000, "foreign_keys": [],
        "indexes": [
            {"name": "PRIMARY", "columns": ["id"], "unique": True, "primary": True, "method": "btree", "scans": 10},
            {"name": "ix_a", "columns": ["a"], "unique": False, "primary": False, "method": "btree", "scans": 50},
            {"name": "ix_a_b", "columns": ["a", "b"], "unique": False, "primary": False, "method": "btree", "scans": 70},
            {"name": "ix_c", "columns": ["c"], "unique": False, "primary": False, "method": "btree", "scans": 0},
        ]}]}
    out = {(c["type"], c["index"]) for c in index_health.cleanup("mysql", data)}
    assert ("drop_redundant", "ix_a") in out
    assert ("drop_unused", "ix_c") in out
    assert not any(i == "PRIMARY" or i == "ix_a_b" for _, i in out)
