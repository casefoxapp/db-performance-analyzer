# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import io
import json
import urllib.parse
from datetime import timedelta

import pytest

from app import alerts, apps, drift, health, locks, markers, plans
from app.advisors import partitioning
from app.collectors import sqlserver
from app.storage import db, get_setting, init_db, iso, set_setting, utcnow


@pytest.fixture(scope="module", autouse=True)
def _db():
    init_db()


def _server(name="srv", engine="mysql"):
    with db() as c:
        row = c.execute("SELECT id FROM servers WHERE name=?", (name,)).fetchone()
        if row:
            return row["id"]
        return c.execute("INSERT INTO servers(name,db_type,host,port,username,encrypted_password,created_at) VALUES(?,?,?,?,?,?,?)",
                         (name, engine, "h", 3306, "u", "x", iso())).lastrowid


# ------------------------------------------------------------------ storage

def test_migration_4_tables():
    with db() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] >= 4
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
    assert {"events", "markers", "api_tokens", "lock_events", "plan_history", "config_snapshots", "config_changes",
            "cloud_metrics", "security_findings", "server_state"} <= names
    assert "role" in cols


# ------------------------------------------------------------------ applications

def test_classify_comment_rule_schema():
    assert apps.classify("SELECT 1", "/* app:billing,route:/api/x */ SELECT 1")[0] == "billing"
    app, detail, how = apps.classify("SELECT 1", "SELECT 1 /*application='checkout',controller='orders'*/")
    assert (app, detail, how) == ("checkout", "controller: orders", "comment")
    rules = [{"app": "reports", "pattern": r"\bFROM\s+report_", "field": "text"}]
    assert apps.classify("SELECT * FROM report_daily", None, "shop", rules)[2] == "rule"
    assert apps.classify("SELECT 1", None, "shop") == ("schema shop", None, "schema")
    assert apps.classify("SELECT 1") == ("untagged", None, "none")


# ------------------------------------------------------------------ locks

INNODB = """
------------------------
LATEST DETECTED DEADLOCK
------------------------
2026-12-01 10:15:42 0x7f3a
*** (1) TRANSACTION:
TRANSACTION 4211, ACTIVE 3 sec starting index read
mysql tables in use 1, locked 1
MySQL thread id 12, OS thread handle 1, query id 99 localhost app updating
UPDATE accounts SET balance = balance - 10 WHERE id = 1
*** (1) HOLDS THE LOCK(S):
RECORD LOCKS space id 5 page no 4 n bits 72 index PRIMARY of table `bank`.`accounts` trx id 4211 lock_mode X locks rec but not gap
*** (1) WAITING FOR THIS LOCK TO BE GRANTED:
RECORD LOCKS space id 5 page no 4 n bits 72 index PRIMARY of table `bank`.`accounts` trx id 4211 lock_mode X locks rec but not gap waiting
*** (2) TRANSACTION:
TRANSACTION 4212, ACTIVE 2 sec starting index read
MySQL thread id 13, OS thread handle 2, query id 100 localhost app updating
UPDATE accounts SET balance = balance + 10 WHERE id = 2
*** (2) WAITING FOR THIS LOCK TO BE GRANTED:
RECORD LOCKS space id 5 page no 4 n bits 72 index PRIMARY of table `bank`.`accounts` trx id 4212 lock_mode X waiting
*** WE ROLL BACK TRANSACTION (2)
------------
TRANSACTIONS
------------
Trx id counter 5000
"""


def test_parse_innodb_deadlock():
    d = locks.parse_innodb_deadlock(INNODB)
    assert d["victim"] == 2
    assert d["time"].startswith("2026-12-01 10:15:42")
    qs = {t["n"]: t["query"] for t in d["transactions"]}
    assert qs[1].startswith("UPDATE accounts SET balance = balance - 10")
    assert qs[2].startswith("UPDATE accounts SET balance = balance + 10")
    assert "Trx id counter" not in d["raw"]
    assert locks.parse_innodb_deadlock("no deadlock here") is None


def test_parse_mssql_deadlock_xml():
    xml = """<deadlock><victim-list><victimProcess id="p1"/></victim-list><process-list>
      <process id="p1" spid="55" loginname="app" hostname="web1" waitresource="KEY: 5:1"><inputbuf>UPDATE a SET x=1</inputbuf></process>
      <process id="p2" spid="56"><inputbuf>UPDATE b SET y=2</inputbuf></process></process-list></deadlock>"""
    d = locks.parse_mssql_deadlock_xml(xml)
    assert [p["victim"] for p in d["processes"]] == [True, False]
    assert d["processes"][1]["query"] == "UPDATE b SET y=2"


def test_lock_waits_merge_into_episodes():
    sid = _server("locks-srv")
    t0 = utcnow()
    w = [{"waiting_id": 7, "blocking_id": 9, "wait_seconds": 5, "waiting_query": "UPDATE t", "blocking_query": "SELECT ... FOR UPDATE"}]
    locks.record_waits(sid, w, t0)
    locks.record_waits(sid, [{**w[0], "wait_seconds": 65}], t0 + timedelta(minutes=1))
    locks.record_waits(sid, w, t0 + timedelta(minutes=30))
    h = locks.history(sid, 1)
    assert len(h["blocking"]) == 2
    assert max(b["wait_sec"] for b in h["blocking"]) == 65
    assert h["top_blockers"][0]["episodes"] == 2


# ------------------------------------------------------------------ plans and drift

def test_plan_signature_ignores_costs():
    a = {"Node Type": "Index Scan", "Relation Name": "orders", "Index Name": "ix_c", "Total Cost": 10, "Plan Rows": 5}
    b = {**a, "Total Cost": 999, "Plan Rows": 500}
    c = {**a, "Node Type": "Seq Scan", "Index Name": None}
    assert plans.signature({"Plan": a})[0] == plans.signature({"Plan": b})[0]
    assert plans.signature({"Plan": a})[0] != plans.signature({"Plan": c})[0]


def test_drift_capture_and_compare():
    a, b = _server("drift-a"), _server("drift-b")
    assert drift.capture(a, {"max_connections": "151", "gtid_executed": "x:1"}) == []
    ch = drift.capture(a, {"max_connections": "500", "gtid_executed": "x:2", "sql_mode": "STRICT"})
    assert {c["name"] for c in ch} == {"max_connections", "sql_mode"}  # gtid_executed is volatile
    assert drift.capture(a, {"max_connections": "500", "gtid_executed": "x:3", "sql_mode": "STRICT"}) == []
    drift.capture(b, {"max_connections": "151", "sql_mode": "STRICT"})
    cmp = drift.compare({"id": a, "name": "drift-a", "db_type": "mysql"}, {"id": b, "name": "drift-b", "db_type": "mysql"})
    assert [r["name"] for r in cmp["rows"]] == ["max_connections"]
    with db() as c:
        ev = c.execute("SELECT kind, title FROM events WHERE server_id=? AND kind='config'", (a,)).fetchall()
    assert ev and "2 setting" in ev[0]["title"]


# ------------------------------------------------------------------ alerts

def test_custom_rules():
    sid = _server("rules-srv")
    set_setting("alert_rules", [
        {"metric": "avg_query_ms", "op": ">", "value": 500, "severity": "warning", "server_id": None, "enabled": True},
        {"metric": "active_sessions", "op": ">=", "value": 50, "severity": "critical", "server_id": sid, "enabled": True},
        {"metric": "cache_hit_pct", "op": "<", "value": 90, "severity": "warning", "server_id": sid + 1000, "enabled": True},
        {"metric": "nope", "op": ">", "value": 1, "severity": "warning"},
        {"metric": "throughput", "op": ">", "value": 1, "severity": "warning", "enabled": False},
    ])
    r = health.custom_rules(sid)
    assert [x[0] for x in r] == ["active_sessions", "avg_query_ms"]  # critical first, others filtered
    assert "(your limit)" in r[0][4]
    assert health._compare(5, "<=", 5) and not health._compare(6, "<=", 5)
    set_setting("alert_rules", [])


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_send_sms_twilio_and_plivo(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts.urllib.request, "urlopen", lambda req, timeout=0: sent.append(req) or _Resp(b"{}"))
    cfg = {"provider": "twilio", "account": "AC123", "token": "tok", "from": "+15550000000", "to": "+15551111111, +15552222222"}
    assert alerts.send_sms("[CRITICAL] down", cfg=cfg) == 2
    assert sent[0].full_url.endswith("/Accounts/AC123/Messages.json")
    body = urllib.parse.parse_qs(sent[0].data.decode())
    assert body["To"] == ["+15551111111"] and body["From"] == ["+15550000000"]
    assert sent[0].get_header("Authorization").startswith("Basic ")
    sent.clear()
    alerts.send_sms("hello", cfg={**cfg, "provider": "plivo", "account": "MA9", "to": "+15553333333"})
    assert sent[0].full_url == "https://api.plivo.com/v1/Account/MA9/Message/"
    assert json.loads(sent[0].data) == {"src": "+15550000000", "dst": "+15553333333", "text": "hello"}
    with pytest.raises(ValueError):
        alerts.send_sms("x", cfg={**cfg, "token": ""})


def test_channel_filters_and_emit_dedupe(monkeypatch):
    sid = _server("emit-srv")
    set_setting("alert_min_severity", "warning")
    sms = {"enabled": True, "min_severity": "critical", "kinds": ["unreachable"]}
    assert alerts.channel_wants(sms, "unreachable", "critical")
    assert not alerts.channel_wants(sms, "anomaly", "critical")
    assert not alerts.channel_wants(sms, "unreachable", "warning")
    assert not alerts.channel_wants({"enabled": True}, "anomaly", "info")
    calls = []
    monkeypatch.setattr(alerts, "deliver", lambda *a, **k: calls.append(a) or ([], []))
    set_setting("alert_channels", None)
    assert alerts.emit(sid, "release", "info", "Release v1", dedupe_key="m1") is not None
    first = alerts.emit(sid, "anomaly", "critical", "CPU high", dedupe_key="cpu")
    again = alerts.emit(sid, "anomaly", "critical", "CPU high", dedupe_key="cpu")
    assert first and not again
    assert alerts.history(10, sid)[0]["title"] == "CPU high"


# ------------------------------------------------------------------ markers, tokens, roles

def test_markers_and_tokens():
    sid = _server("mk-srv")
    tid, raw = markers.create_token("ci")
    assert raw.startswith("dpa_") and markers.check_token(raw) and not markers.check_token(raw + "x")
    assert markers.list_tokens()[-1]["prefix"] == raw[:10]
    mid = markers.create("Deploy", server="mk-srv", version="v2", source="api")
    m = markers.list_markers(sid)
    assert m[0]["id"] == mid and m[0]["version"] == "v2"
    assert markers.nearest_before(sid, utcnow() + timedelta(minutes=5))["id"] == mid
    imp = markers.impact(sid, mid)
    assert imp["verdict"] == "waiting"
    markers.delete_token(tid)
    assert not markers.check_token(raw)


def test_viewer_is_read_only():
    from fastapi.testclient import TestClient
    from app.main import app
    from app.security import create_token, hash_password
    with db() as c:
        c.execute("INSERT OR IGNORE INTO users(username,password_hash,role) VALUES(?,?,?)", ("admin1", hash_password("x" * 12), "admin"))
        c.execute("INSERT OR IGNORE INTO users(username,password_hash,role) VALUES(?,?,?)", ("viewer1", hash_password("x" * 12), "viewer"))
    client = TestClient(app)
    v = {"Authorization": f"Bearer {create_token('viewer1')}"}
    a = {"Authorization": f"Bearer {create_token('admin1')}"}
    assert client.get("/api/me", headers=v).json()["role"] == "viewer"
    assert client.get("/api/servers", headers=v).status_code == 200
    assert client.post("/api/markers", json={"title": "x"}, headers=v).status_code == 403
    assert client.put("/api/settings/general", json={}, headers=v).status_code == 403
    assert client.get("/api/settings/alerts", headers=v).status_code == 403
    assert client.post("/api/markers", json={"title": "from admin"}, headers=a).status_code == 200
    _, raw = markers.create_token("pipeline")
    r = client.post("/api/markers", json={"title": "from CI", "version": "abc"}, headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200
    assert client.get("/api/settings/tokens", headers={"Authorization": f"Bearer {raw}"}).status_code == 401


# ------------------------------------------------------------------ partitioning and SQL Server

def test_partitioning_advice():
    sid = _server("part-srv")
    big = {"schema": "shop", "name": "events", "rows": 5_000_000, "data_bytes": 3 * 1024 ** 3, "index_bytes": 0,
           "partitioned": False,
           "columns": [{"name": "id", "type": "bigint", "base_type": "bigint"}, {"name": "created_at", "type": "datetime", "base_type": "datetime"}],
           "indexes": [{"name": "PRIMARY", "columns": ["id"], "primary": True, "unique": True}]}
    small = {**big, "name": "tiny", "rows": 10, "data_bytes": 1000}
    res = partitioning.advise({"id": sid, "db_type": "mysql"}, {"tables": [big, small]})
    items = res["items"] if isinstance(res, dict) else res
    assert [i["table"] for i in items] == ["events"]
    assert items[0]["column"] == "created_at"
    assert items[0]["archive_sql"]


def test_sqlserver_normalize_literals():
    n = sqlserver.normalize_literals("SELECT * FROM t WHERE a = 42 AND b = N'x''y' AND c IN (1, 2, 3) AND d = 0x1F")
    assert "42" not in n and "x''y" not in n and "0x1F" not in n
    assert n.count("?") >= 4
