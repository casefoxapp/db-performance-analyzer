# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import json
import sqlite3
from contextlib import contextmanager
from .config import DB_PATH

# Each entry runs once, in order; PRAGMA user_version records how many have run.
# Never edit an entry that has shipped: append a new one instead.
MIGRATIONS = [
    # 1: original v0.1 schema
    """
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS servers(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,db_type TEXT NOT NULL,host TEXT NOT NULL,port INTEGER NOT NULL,database_name TEXT,username TEXT NOT NULL,encrypted_password TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS workload_snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT,server_id INTEGER NOT NULL,collected_at TEXT NOT NULL,source TEXT NOT NULL,digest TEXT,query_text TEXT,calls INTEGER,total_ms REAL,mean_ms REAL,rows_examined INTEGER,rows_returned INTEGER,metadata TEXT,FOREIGN KEY(server_id) REFERENCES servers(id));
    CREATE TABLE IF NOT EXISTS imports(id INTEGER PRIMARY KEY AUTOINCREMENT,server_id INTEGER,filename TEXT NOT NULL,imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,records_read INTEGER NOT NULL DEFAULT 0);
    """,
    # 2: scheduled collection, deltas, health, schema, advisor, AI
    """
    ALTER TABLE servers ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE servers ADD COLUMN collect_interval_sec INTEGER NOT NULL DEFAULT 60;
    ALTER TABLE servers ADD COLUMN ssl_mode TEXT NOT NULL DEFAULT 'prefer';
    ALTER TABLE servers ADD COLUMN last_collected_at TEXT;
    ALTER TABLE servers ADD COLUMN last_error TEXT;
    ALTER TABLE servers ADD COLUMN server_version TEXT;
    ALTER TABLE servers ADD COLUMN environment TEXT NOT NULL DEFAULT 'production';
    CREATE INDEX IF NOT EXISTS ix_workload_server ON workload_snapshots(server_id, id);

    CREATE TABLE query_stats(
        server_id INTEGER NOT NULL, qkey TEXT NOT NULL, digest TEXT, schema_name TEXT,
        query_text TEXT, sample_text TEXT, first_seen TEXT, last_seen TEXT,
        calls REAL, total_ms REAL, lock_ms REAL, rows_examined REAL, rows_returned REAL, rows_affected REAL,
        no_index_used REAL, no_good_index_used REAL, tmp_disk_tables REAL, select_scan REAL, sort_rows REAL,
        extra TEXT,
        PRIMARY KEY(server_id, qkey),
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE TABLE query_deltas(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, qkey TEXT NOT NULL,
        collected_at TEXT NOT NULL, interval_sec REAL,
        calls REAL, total_ms REAL, rows_examined REAL, rows_returned REAL, no_index_used REAL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_qd_server_time ON query_deltas(server_id, collected_at);
    CREATE INDEX ix_qd_server_key ON query_deltas(server_id, qkey, collected_at);

    CREATE TABLE health_samples(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, collected_at TEXT NOT NULL,
        metrics TEXT NOT NULL, raw TEXT NOT NULL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_health_server_time ON health_samples(server_id, collected_at);

    CREATE TABLE anomalies(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, metric TEXT NOT NULL,
        severity TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT,
        value REAL, baseline REAL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, resolved_at TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_anomalies_server ON anomalies(server_id, resolved_at);

    CREATE TABLE schema_snapshots(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, collected_at TEXT NOT NULL, data TEXT NOT NULL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);

    CREATE TABLE advisor_runs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, created_at TEXT NOT NULL,
        finished_at TEXT, status TEXT NOT NULL, error TEXT, use_ai INTEGER NOT NULL DEFAULT 0, result TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);

    CREATE TABLE ai_reports(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, kind TEXT NOT NULL, created_at TEXT NOT NULL,
        finished_at TEXT, status TEXT NOT NULL, error TEXT, request TEXT, result TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);

    CREATE TABLE ai_calls(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, kind TEXT NOT NULL, model TEXT,
        prompt_tokens INTEGER, completion_tokens INTEGER, ok INTEGER NOT NULL, error TEXT);

    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
    """,
    # 3: schema change log, table size history, index impact tracking
    """
    CREATE TABLE schema_changes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, detected_at TEXT NOT NULL,
        previous_at TEXT, kind TEXT NOT NULL, schema_name TEXT, table_name TEXT, object_name TEXT, detail TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_schema_changes ON schema_changes(server_id, detected_at);

    CREATE TABLE table_sizes(
        server_id INTEGER NOT NULL, collected_at TEXT NOT NULL, schema_name TEXT NOT NULL, table_name TEXT NOT NULL,
        rows REAL, data_bytes REAL, index_bytes REAL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_table_sizes ON table_sizes(server_id, collected_at);

    CREATE TABLE index_tracking(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, detected_at TEXT NOT NULL, previous_at TEXT,
        schema_name TEXT, table_name TEXT, index_name TEXT, columns TEXT, query_keys TEXT, suggestion TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    """,
    # 4 (v0.4): alert channels and history, release markers, API tokens, lock history, plan history,
    # configuration drift, CloudWatch, security checks, roles, per-server options
    """
    ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'admin';
    ALTER TABLE servers ADD COLUMN options TEXT;

    CREATE TABLE events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, created_at TEXT NOT NULL, kind TEXT NOT NULL,
        severity TEXT NOT NULL, title TEXT NOT NULL, detail TEXT, dedupe_key TEXT, sent_to TEXT, send_error TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_events_time ON events(created_at);
    CREATE INDEX ix_events_dedupe ON events(dedupe_key, created_at);

    CREATE TABLE markers(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, at TEXT NOT NULL, created_at TEXT NOT NULL,
        title TEXT NOT NULL, version TEXT, url TEXT, source TEXT, created_by TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_markers_time ON markers(at);

    CREATE TABLE api_tokens(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, prefix TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL, created_by TEXT, last_used_at TEXT);

    CREATE TABLE lock_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, kind TEXT NOT NULL, ekey TEXT NOT NULL,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, wait_sec REAL, samples INTEGER NOT NULL DEFAULT 1,
        waiting_query TEXT, blocking_query TEXT, waiting_id TEXT, blocking_id TEXT, detail TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_lock_events ON lock_events(server_id, last_seen);
    CREATE INDEX ix_lock_events_key ON lock_events(server_id, ekey);

    CREATE TABLE plan_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, qkey TEXT NOT NULL, captured_at TEXT NOT NULL,
        signature TEXT NOT NULL, summary TEXT, plan TEXT, mean_ms REAL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_plan_history ON plan_history(server_id, qkey, captured_at);

    CREATE TABLE config_snapshots(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, captured_at TEXT NOT NULL, hash TEXT NOT NULL,
        data TEXT NOT NULL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE TABLE config_changes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, detected_at TEXT NOT NULL, previous_at TEXT,
        name TEXT NOT NULL, old_value TEXT, new_value TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_config_changes ON config_changes(server_id, detected_at);

    CREATE TABLE cloud_metrics(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, collected_at TEXT NOT NULL, metrics TEXT NOT NULL,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_cloud_metrics ON cloud_metrics(server_id, collected_at);

    CREATE TABLE security_findings(
        id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER NOT NULL, fkey TEXT NOT NULL, severity TEXT NOT NULL,
        title TEXT NOT NULL, detail TEXT, fix TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, resolved_at TEXT,
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    CREATE INDEX ix_security_findings ON security_findings(server_id, resolved_at);

    CREATE TABLE server_state(
        server_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT, updated_at TEXT NOT NULL,
        PRIMARY KEY(server_id, key),
        FOREIGN KEY(server_id) REFERENCES servers(id) ON DELETE CASCADE);
    """,
]


@contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db():
    c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        version = c.execute("PRAGMA user_version").fetchone()[0]
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            c.executescript("BEGIN;" + script + f";PRAGMA user_version={number};COMMIT;")
    finally:
        c.close()


def get_setting(key, default=None):
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(key, value):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, json.dumps(value)))


def get_state(server_id, key, default=None):
    """Small per-server values that change over time (last check times, replication status...)."""
    with db() as c:
        row = c.execute("SELECT value FROM server_state WHERE server_id=? AND key=?", (server_id, key)).fetchone()
    return json.loads(row["value"]) if row and row["value"] is not None else default


def set_state(server_id, key, value):
    with db() as c:
        c.execute("INSERT INTO server_state(server_id,key,value,updated_at) VALUES(?,?,?,?) "
                  "ON CONFLICT(server_id,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                  (server_id, key, json.dumps(value, default=str), iso()))


def server_options(server):
    """Per-server options stored as JSON in servers.options (application rules, CloudWatch, disk size)."""
    raw = server.get("options") if isinstance(server, dict) else None
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def utcnow():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or utcnow()).isoformat(timespec="seconds")
