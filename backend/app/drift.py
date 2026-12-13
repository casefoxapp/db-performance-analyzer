# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Configuration drift: a full copy of the server's settings is kept whenever it changes, every
change is logged (and alerted), and any two servers' settings can be compared side by side."""
import hashlib
import json
from datetime import timedelta
from .storage import db, iso, utcnow
from .alerts import emit

# Values that change on their own and aren't configuration
VOLATILE = {"gtid_executed", "gtid_purged", "gtid_owned", "timestamp", "rand_seed1", "rand_seed2", "pseudo_thread_id",
            "insert_id", "last_insert_id", "identity", "warning_count", "error_count", "innodb_buffer_pool_dump_now",
            "innodb_buffer_pool_load_now", "gtid_next", "original_commit_timestamp", "immediate_server_version",
            "original_server_version", "transaction_isolation", "tx_isolation", "transaction_read_only", "tx_read_only",
            "sql_log_bin", "session_track_gtids"}
KEEP_SNAPSHOTS = 60


def _clean(settings):
    return {k: v for k, v in settings.items() if k not in VOLATILE}


def capture(server_id, settings, now=None):
    """Store the settings if they changed; log and alert the differences. Returns the changes."""
    now = now or utcnow()
    data = _clean(settings)
    h = hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()
    with db() as c:
        last = c.execute("SELECT captured_at, hash, data FROM config_snapshots WHERE server_id=? ORDER BY id DESC LIMIT 1",
                         (server_id,)).fetchone()
        if last and last["hash"] == h:
            return []
        c.execute("INSERT INTO config_snapshots(server_id,captured_at,hash,data) VALUES(?,?,?,?)",
                  (server_id, iso(now), h, json.dumps(data)))
        c.execute("DELETE FROM config_snapshots WHERE server_id=? AND id NOT IN (SELECT id FROM config_snapshots WHERE server_id=? "
                  "ORDER BY id DESC LIMIT ?)", (server_id, server_id, KEEP_SNAPSHOTS))
        if not last:
            return []
        old = json.loads(last["data"])
        changes = []
        for k in sorted(set(old) | set(data)):
            if old.get(k) != data.get(k):
                changes.append({"name": k, "old_value": old.get(k), "new_value": data.get(k)})
                c.execute("INSERT INTO config_changes(server_id,detected_at,previous_at,name,old_value,new_value) VALUES(?,?,?,?,?,?)",
                          (server_id, iso(now), last["captured_at"], k, old.get(k), data.get(k)))
    if changes:
        lines = [f"{ch['name']}: {ch['old_value'] if ch['old_value'] is not None else '(not set)'} → "
                 f"{ch['new_value'] if ch['new_value'] is not None else '(removed)'}" for ch in changes[:12]]
        more = f"\n…and {len(changes) - 12} more" if len(changes) > 12 else ""
        emit(server_id, "config", "warning", f"{len(changes)} setting(s) changed", "\n".join(lines) + more,
             dedupe_key=f"config:{iso(now)}", tab="tuning")
    return changes


def changes(server_id, days=90):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT detected_at, previous_at, name, old_value, new_value FROM config_changes WHERE server_id=? AND detected_at>=? "
            "ORDER BY id DESC LIMIT 500", (server_id, iso(utcnow() - timedelta(days=days))))]


def latest(server_id):
    with db() as c:
        row = c.execute("SELECT captured_at, data FROM config_snapshots WHERE server_id=? ORDER BY id DESC LIMIT 1",
                        (server_id,)).fetchone()
    return (json.loads(row["data"]), row["captured_at"]) if row else ({}, None)


def compare(server_a, server_b, only_different=True):
    a, a_at = latest(server_a["id"])
    b, b_at = latest(server_b["id"])
    rows, same = [], 0
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if va == vb:
            same += 1
            if only_different:
                continue
        rows.append({"name": k, "a": va, "b": vb, "different": va != vb})
    return {"a": {"id": server_a["id"], "name": server_a["name"], "db_type": server_a["db_type"], "captured_at": a_at},
            "b": {"id": server_b["id"], "name": server_b["name"], "db_type": server_b["db_type"], "captured_at": b_at},
            "rows": rows, "same": same, "different": sum(1 for r in rows if r["different"]),
            "same_engine": server_a["db_type"] == server_b["db_type"]}
