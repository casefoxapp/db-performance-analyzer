# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""API for the 0.4 features: alert channels and history, weekly report, release markers and API
tokens, regressions and plan history, locks, applications, replication, configuration drift,
CloudWatch, per-server options, security checks and partitioning advice."""
import json
from fastapi import APIRouter, Depends, Header, HTTPException

from .storage import db, get_setting, set_setting, server_options, get_state
from .security import encrypt_secret, read_token
from . import alerts, reports, markers, plans, locks, apps, drift, cloudwatch, security_checks, service, health
from .schemas import AlertSettings, ChannelTest, MarkerCreate, TokenCreate, ServerOptions

router = APIRouter(prefix="/api")


def user_role(username):
    with db() as c:
        row = c.execute("SELECT role FROM users WHERE username=?", (username,)).fetchone()
    return (row["role"] if row else None) or "admin"


def current_user(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Authentication required")
    try:
        return read_token(authorization.split(" ", 1)[1])
    except Exception:
        raise HTTPException(401, "Invalid or expired session")


def require_admin(user=Depends(current_user)):
    if user_role(user) != "admin":
        raise HTTPException(403, "Read-only account: ask an administrator to make this change.")
    return user


def _server(server_id):
    s = service.get_server(server_id)
    if not s:
        raise HTTPException(404, "Server not found")
    return s


# ------------------------------------------------------------------ alerts & reports

@router.get("/settings/alerts")
def get_alerts(user=Depends(require_admin)):
    ch = alerts.channels()
    sms = dict(ch.get("sms") or {})
    sms["has_token"] = bool(get_setting("sms_token_enc"))
    ch["sms"] = sms
    kinds = alerts.kinds_enabled()
    return {"min_severity": alerts.min_severity(), "channels": ch,
            "kinds": [{"key": k, "label": v, "enabled": kinds[k]} for k, v in alerts.KINDS.items()],
            "rules": get_setting("alert_rules") or [], "metrics": health.metric_defs(),
            "public_url": get_setting("public_url", ""),
            "smtp": {"host": get_setting("smtp_host", ""), "port": get_setting("smtp_port", 587), "user": get_setting("smtp_user", ""),
                     "from": get_setting("smtp_from", ""), "security": get_setting("smtp_security", "starttls"),
                     "has_password": bool(get_setting("smtp_password_enc"))},
            "report": {"enabled": get_setting("report_enabled", False), "day": get_setting("report_day", 0),
                       "hour": get_setting("report_hour", 7), "to": get_setting("report_to", ""),
                       "last_sent": get_setting("report_last_sent"), "last_error": get_setting("report_last_error")}}


@router.put("/settings/alerts")
def put_alerts(req: AlertSettings, user=Depends(require_admin)):
    ch = {}
    for name in ("email", "slack", "teams", "webhook"):
        c = getattr(req, name)
        ch[name] = {"enabled": c.enabled, "url": (c.url or "").strip(), "to": (c.to or "").strip(),
                    "min_severity": c.min_severity, "kinds": c.kinds}
    s = req.sms
    ch["sms"] = {"enabled": s.enabled, "provider": s.provider, "account": (s.account or "").strip(),
                 "sender": (s.sender or "").strip(), "to": (s.to or "").strip(), "min_severity": s.min_severity or "critical",
                 "kinds": s.kinds}
    if s.token is not None:
        set_setting("sms_token_enc", encrypt_secret(s.token.strip()) if s.token.strip() else None)
    set_setting("alert_channels", ch)
    set_setting("alert_min_severity", req.min_severity)
    set_setting("alert_kinds", {k: bool(req.kinds.get(k, True)) for k in alerts.KINDS})
    set_setting("alert_rules", [r.model_dump() for r in req.rules])
    set_setting("public_url", (req.public_url or "").strip().rstrip("/"))
    for k in ("smtp_host", "smtp_port", "smtp_user", "smtp_from", "smtp_security", "report_enabled", "report_day", "report_hour",
              "report_to"):
        v = getattr(req, k)
        set_setting(k, v.strip() if isinstance(v, str) else v)
    if req.smtp_password is not None:
        set_setting("smtp_password_enc", encrypt_secret(req.smtp_password) if req.smtp_password else None)
    # keep 0.3's single webhook setting in step for anyone downgrading
    set_setting("webhook_url", ch["webhook"]["url"] if ch["webhook"]["enabled"] else "")
    set_setting("webhook_min_severity", req.min_severity)
    return {"success": True}


@router.post("/settings/alerts/test")
def test_channel(req: ChannelTest, user=Depends(require_admin)):
    sent, errors = alerts.deliver("Test alert from DB Performance Analyzer", "If you can read this, this channel works.",
                                  "info", None, None, only=req.channel)
    if errors or not sent:
        raise HTTPException(400, "; ".join(errors) or "Nothing was sent.")
    return {"success": True}


@router.get("/alerts/history")
def alert_history(server_id: int | None = None, limit: int = 200, user=Depends(current_user)):
    return alerts.history(min(max(limit, 1), 1000), server_id)


@router.get("/reports/weekly/preview")
def report_preview(user=Depends(current_user)):
    r = reports.build()
    return {"subject": r["subject"], "html": r["html"], "recipients": reports.recipients()}


@router.post("/reports/weekly/send")
def report_send(user=Depends(require_admin)):
    try:
        r = reports.send()
    except Exception as e:
        raise HTTPException(400, f"Could not send the report: {e}")
    return {"success": True, "subject": r["subject"], "recipients": reports.recipients()}


# ------------------------------------------------------------------ release markers & tokens

@router.get("/markers")
def list_markers(server_id: int | None = None, hours: float = 24 * 30, user=Depends(current_user)):
    return markers.list_markers(server_id, hours)


@router.post("/markers")
def create_marker(req: MarkerCreate, authorization: str | None = Header(default=None)):
    """Deploy pipelines call this with an API token (Settings → Integrations); people with an admin session."""
    raw = authorization.split(" ", 1)[1] if authorization and authorization.startswith("Bearer ") else ""
    tok = markers.check_token(raw)
    if tok:
        who, source = f"token:{tok['name']}", "api"
    else:
        who = current_user(authorization)
        if user_role(who) != "admin":
            raise HTTPException(403, "Read-only account.")
        source = "manual"
    try:
        mid = markers.create(req.title, req.server, req.at, req.version, req.url, source, who)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"success": True, "id": mid}


@router.delete("/markers/{marker_id}")
def delete_marker(marker_id: int, user=Depends(require_admin)):
    markers.delete(marker_id)
    return {"success": True}


@router.get("/servers/{server_id}/markers/{marker_id}/impact")
def marker_impact(server_id: int, marker_id: int, hours: float = 2, user=Depends(current_user)):
    _server(server_id)
    r = markers.impact(server_id, marker_id, max(0.25, min(hours, 48)))
    if not r:
        raise HTTPException(404, "Marker not found")
    return r


@router.get("/settings/tokens")
def list_tokens(user=Depends(require_admin)):
    return markers.list_tokens()


@router.post("/settings/tokens")
def create_token(req: TokenCreate, user=Depends(require_admin)):
    tid, raw = markers.create_token(req.name.strip(), user)
    return {"id": tid, "name": req.name.strip(), "token": raw}


@router.delete("/settings/tokens/{token_id}")
def delete_token(token_id: int, user=Depends(require_admin)):
    markers.delete_token(token_id)
    return {"success": True}


# ------------------------------------------------------------------ regressions, plans, locks, applications

@router.get("/servers/{server_id}/regressions")
def regressions(server_id: int, user=Depends(current_user)):
    _server(server_id)
    return {"regressions": plans.regressions_with_releases(server_id), "plan_changes": plans.history(server_id),
            "plans_checked_at": get_state(server_id, "plans_checked_at")}


@router.get("/servers/{server_id}/plans")
def plan_history(server_id: int, qkey: str, user=Depends(current_user)):
    _server(server_id)
    return plans.history(server_id, qkey)


@router.get("/servers/{server_id}/locks")
def lock_history(server_id: int, days: int = 7, user=Depends(current_user)):
    _server(server_id)
    return locks.history(server_id, max(1, min(days, 90)))


@router.get("/servers/{server_id}/applications")
def applications(server_id: int, hours: float = 24, user=Depends(current_user)):
    return apps.workload(_server(server_id), max(1, min(hours, 24 * 90)))


# ------------------------------------------------------------------ replication, drift, CloudWatch

@router.get("/servers/{server_id}/replication")
def replication(server_id: int, live: bool = False, user=Depends(current_user)):
    s = _server(server_id)
    if live:
        from .collectors.connections import connect
        from . import replication as repl
        try:
            with connect(s) as conn:
                mod = service.engine_module(s)
                return repl.check(server_id, mod.replication_status(conn))
        except Exception as e:
            raise HTTPException(400, f"Could not read replication status: {type(e).__name__}: {e}")
    return get_state(server_id, "replication") or {"role": None, "channels": [], "replicas": []}


@router.get("/servers/{server_id}/config-changes")
def config_changes(server_id: int, days: int = 90, user=Depends(current_user)):
    _server(server_id)
    snap, at = drift.latest(server_id)
    return {"changes": drift.changes(server_id, days), "snapshot_at": at, "settings_count": len(snap)}


@router.get("/config/compare")
def config_compare(a: int, b: int, all: bool = False, user=Depends(current_user)):
    return drift.compare(_server(a), _server(b), only_different=not all)


@router.get("/servers/{server_id}/cloudwatch")
def cloud_metrics(server_id: int, hours: float = 24, user=Depends(current_user)):
    s = _server(server_id)
    out = cloudwatch.series(server_id, max(1, min(hours, 24 * 30)))
    out["configured"] = cloudwatch.config(s) is not None
    out["forecast"] = cloudwatch.forecast(s)
    return out


@router.post("/servers/{server_id}/cloudwatch/test")
def cloud_test(server_id: int, user=Depends(require_admin)):
    s = _server(server_id)
    cw = cloudwatch.config(s)
    if not cw:
        raise HTTPException(400, "Turn CloudWatch on and enter the region and DB instance (or cluster) identifier first.")
    try:
        values = cloudwatch.fetch(cw)
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")
    if not values:
        raise HTTPException(400, "Connected, but CloudWatch returned no data for that identifier in the last 15 minutes.")
    cloudwatch.collect(s, force=True)
    return {"success": True, "values": values}


@router.get("/servers/{server_id}/options")
def get_options(server_id: int, user=Depends(current_user)):
    o = server_options(_server(server_id))
    cw = dict(o.get("cloudwatch") or {})
    cw["has_secret"] = bool(cw.pop("secret_access_key_enc", None))
    return {"app_rules": o.get("app_rules") or [], "cloudwatch": cw, "disk_size_gb": o.get("disk_size_gb")}


@router.put("/servers/{server_id}/options")
def put_options(server_id: int, req: ServerOptions, user=Depends(require_admin)):
    s = _server(server_id)
    old = server_options(s)
    cw_old = old.get("cloudwatch") or {}
    cw = req.cloudwatch.model_dump()
    secret = cw.pop("secret_access_key")
    cw = {k: (v.strip() if isinstance(v, str) else v) for k, v in cw.items()}
    if secret is None:
        if cw_old.get("secret_access_key_enc"):
            cw["secret_access_key_enc"] = cw_old["secret_access_key_enc"]
    elif secret.strip():
        cw["secret_access_key_enc"] = encrypt_secret(secret.strip())
    import re
    for r in req.app_rules:
        try:
            re.compile(r.pattern)
        except re.error as e:
            raise HTTPException(400, f"Rule for {r.app}: the pattern isn't a valid regular expression ({e}).")
    opts = {**old, "app_rules": [r.model_dump() for r in req.app_rules], "cloudwatch": cw, "disk_size_gb": req.disk_size_gb}
    with db() as c:
        c.execute("UPDATE servers SET options=? WHERE id=?", (json.dumps(opts), server_id))
    return {"success": True}


# ------------------------------------------------------------------ security & partitioning

@router.get("/servers/{server_id}/security")
def security(server_id: int, user=Depends(current_user)):
    _server(server_id)
    return security_checks.list_findings(server_id)


@router.post("/servers/{server_id}/security/run")
def security_run(server_id: int, user=Depends(require_admin)):
    s = _server(server_id)
    from .collectors.connections import connect
    try:
        with connect(s) as conn:
            security_checks.run(s, conn)
    except Exception as e:
        raise HTTPException(400, f"Security check failed: {type(e).__name__}: {e}")
    return security_checks.list_findings(server_id)


@router.get("/servers/{server_id}/partitioning")
def partitioning(server_id: int, user=Depends(current_user)):
    s = _server(server_id)
    from .advisors import partitioning as part
    return part.advise(s, service.latest_schema(server_id))
