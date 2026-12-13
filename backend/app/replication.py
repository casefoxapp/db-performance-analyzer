# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Replication status per server and alerts when replication stops, breaks or loses a replica.
Lag itself is covered by the health metric replication_lag_sec and its alerts."""
from .storage import get_state, set_state, iso
from .alerts import emit

SLOT_RETAINED_WARN = 5 * 1024 ** 3  # an inactive slot holding back 5 GB of WAL


def _running(v):
    return str(v or "").lower() in ("yes", "on", "true", "streaming", "1", "healthy", "synchronized", "synchronizing")


def check(server_id, status):
    prev = get_state(server_id, "replication") or {}
    status = {**status, "checked_at": iso()}
    set_state(server_id, "replication", status)
    for ch in status.get("channels", []):
        name = ch.get("channel") or "default"
        ok = _running(ch.get("io_running")) and _running(ch.get("sql_running"))
        was = next((p for p in prev.get("channels", []) if (p.get("channel") or "default") == name), None)
        was_ok = was is None or (_running(was.get("io_running")) and _running(was.get("sql_running")))
        if not ok:
            err = ch.get("last_sql_error") or ch.get("last_io_error") or ch.get("state") or ""
            emit(server_id, "replication", "critical", "Replication stopped" + (f" (channel {name})" if ch.get("channel") else ""),
                 f"Receiving: {ch.get('io_running')}, applying: {ch.get('sql_running')}. Source {ch.get('source')}. {err}".strip(),
                 dedupe_key=f"stopped:{name}", tab="replication", repeat_hours=2)
        elif was is not None and not was_ok:
            emit(server_id, "replication", "info", "Replication running again", f"Source {ch.get('source')}.",
                 dedupe_key=f"resumed:{name}", tab="replication", repeat_hours=1)
    if prev.get("replicas") is not None and status.get("replicas") is not None:
        before, now = len(prev["replicas"]), len(status["replicas"])
        if now < before:
            gone = {r.get("client") for r in prev["replicas"]} - {r.get("client") for r in status["replicas"]}
            emit(server_id, "replication", "warning", "A replica disconnected",
                 f"{before} replica(s) were connected, now {now}." + (f" Missing: {', '.join(str(g) for g in gone if g)}." if gone else ""),
                 dedupe_key=f"replicas:{now}", tab="replication", repeat_hours=2)
    for s in status.get("slots", []):
        if not s.get("active") and (s.get("retained_bytes") or 0) >= SLOT_RETAINED_WARN:
            emit(server_id, "disk", "warning", f"Inactive replication slot {s['name']} is holding WAL",
                 f"{s['retained_bytes'] / 1024 ** 3:.1f} GB of WAL can't be removed until the slot is used or dropped "
                 f"(SELECT pg_drop_replication_slot('{s['name']}'); if it's no longer needed).",
                 dedupe_key=f"slot:{s['name']}", tab="replication", repeat_hours=24)
    return status
