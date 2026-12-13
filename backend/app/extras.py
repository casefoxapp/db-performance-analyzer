# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Work done after each collection, while the monitoring connection is still open: lock and
deadlock history, replication status, and (less often) configuration drift, plan snapshots and
security checks. Each part is independent: one failing never stops the others or the cycle."""
import logging
from datetime import timedelta
from .storage import iso, utcnow, get_state, set_state

log = logging.getLogger("dpa.extras")
DRIFT_EVERY_MIN = 60
HOURLY = 60


def _due(server_id, key, minutes):
    last = get_state(server_id, key)
    return not last or last < iso(utcnow() - timedelta(minutes=minutes))


def _safe(name, fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        log.warning("%s failed: %s: %s", name, type(e).__name__, e)
        return None


def after_collect(server, conn, mod, raw, prev_raw, now):
    sid, engine = server["id"], server["db_type"]
    from . import locks, replication, drift, plans, security_checks

    if raw.get("blocked_sessions", 1) and hasattr(mod, "lock_waits"):
        waits = _safe("lock waits", mod.lock_waits, conn)
        if waits:
            locks.record_waits(sid, waits, now)

    if engine == "mysql":
        grew = prev_raw is None or raw.get("deadlocks") is None or raw.get("deadlocks", 0) > (prev_raw or {}).get("deadlocks", 0)
        if grew:
            _safe("innodb deadlocks", locks.check_mysql, sid, conn)
    elif engine == "sqlserver":
        _safe("sqlserver deadlocks", mod.check_deadlocks, sid, conn)
    else:
        _safe("deadlock counter", locks.check_counter, sid, prev_raw, raw, engine)

    if hasattr(mod, "replication_status"):
        st = _safe("replication status", mod.replication_status, conn)
        if st is not None:
            _safe("replication check", replication.check, sid, st)

    if _due(sid, "config_checked_at", DRIFT_EVERY_MIN):
        set_state(sid, "config_checked_at", iso(now))
        settings = _safe("settings snapshot", mod.full_settings, conn)
        if settings:
            _safe("config drift", drift.capture, sid, settings, now)

    if _due(sid, "plans_checked_at", plans.PLAN_EVERY_HOURS * 60):
        set_state(sid, "plans_checked_at", iso(now))
        from .service import latest_schema
        _safe("plan capture", plans.capture, server, conn, latest_schema(sid), now)

    if security_checks.due(sid):
        _safe("security checks", security_checks.run, server, conn)


def after_cycle(server, now):
    """Work that doesn't need the database connection."""
    from . import cloudwatch, plans
    _safe("cloudwatch", cloudwatch.collect, server)
    if _due(server["id"], "hourly_at", HOURLY):
        set_state(server["id"], "hourly_at", iso(now))
        _safe("regression alerts", plans.alert_regressions, server["id"], now)
        _safe("disk forecast", cloudwatch.check_disk, server)
