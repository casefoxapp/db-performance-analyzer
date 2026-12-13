# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Alerts: every event is recorded in the `events` table (alert history) and sent to the
channels that are switched on: e-mail (SMTP), Slack, Microsoft Teams and a generic JSON webhook.
Sending happens on a background thread so a slow mail server never holds up collection."""
import html
import json
import logging
import smtplib
import ssl
import threading
import urllib.error
import urllib.request
from email.message import EmailMessage
from datetime import timedelta
from .storage import db, get_setting, iso, utcnow

log = logging.getLogger("dpa.alerts")
RANK = {"info": 0, "warning": 1, "critical": 2}

# What can raise an alert; each kind can be switched off in Settings -> Alerts & reports.
KINDS = {
    "unreachable": "Server unreachable or back online",
    "anomaly": "Unusual metrics and safety limits",
    "regression": "Query regressions and plan changes",
    "replication": "Replication stopped or broken",
    "deadlock": "Deadlocks",
    "config": "Configuration changes",
    "security": "New security findings",
    "disk": "Disk space running out",
    "release": "Release markers",
}
# The same alert is not sent again within this many hours (it stays visible in the app).
REPEAT_HOURS = 6


def channels():
    """Channel settings, upgraded from the single webhook of 0.3 when needed."""
    ch = get_setting("alert_channels")
    if ch is None:
        old = get_setting("webhook_url", "") or ""
        kind = "slack" if "hooks.slack.com" in old else "teams" if ("office.com" in old or "logic.azure.com" in old
                                                                       or "powerplatform.com" in old) else "webhook"
        ch = {"email": {"enabled": False, "to": ""}, "slack": {"enabled": False, "url": ""},
              "teams": {"enabled": False, "url": ""}, "webhook": {"enabled": False, "url": ""}}
        if old:
            ch[kind] = {"enabled": True, "url": old}
    ch.setdefault("sms", {"enabled": False, "provider": "twilio", "account": "", "sender": "", "to": "",
                          "min_severity": "critical", "kinds": ["unreachable", "anomaly", "replication", "disk"]})
    return ch


def min_severity():
    return get_setting("alert_min_severity") or get_setting("webhook_min_severity", "warning")


def kinds_enabled():
    saved = get_setting("alert_kinds") or {}
    return {k: bool(saved.get(k, True)) for k in KINDS}


# ------------------------------------------------------------------ channel senders

def _post_json(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()


def _icon(severity):
    return {"critical": "🔴", "warning": "🟠"}.get(severity, "🔵")


def send_slack(url, title, detail, severity, server_name=None, link=None):
    where = f" on {server_name}" if server_name else ""
    text = f"{_icon(severity)} *{title}*{where}\n{detail}" + (f"\n<{link}|Open in DB Performance Analyzer>" if link else "")
    _post_json(url, {"text": text})


def send_teams(url, title, detail, severity, server_name=None, link=None):
    """Adaptive Card, accepted by Teams Workflows webhooks and by the older incoming-webhook connectors."""
    color = {"critical": "Attention", "warning": "Warning"}.get(severity, "Accent")
    body = [{"type": "TextBlock", "text": f"{_icon(severity)} {title}", "weight": "Bolder", "size": "Medium",
             "color": color, "wrap": True}]
    if server_name:
        body.append({"type": "TextBlock", "text": f"Server: {server_name}", "isSubtle": True, "spacing": "None"})
    body.append({"type": "TextBlock", "text": detail or " ", "wrap": True})
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
            "body": body}
    if link:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open", "url": link}]
    _post_json(url, {"type": "message", "attachments": [
        {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}]})


def sms_config():
    from .security import decrypt_secret
    s = (channels().get("sms") or {})
    enc = get_setting("sms_token_enc")
    return {"provider": s.get("provider") or "twilio", "account": s.get("account") or "",
            "token": decrypt_secret(enc) if enc else "", "from": s.get("sender") or "", "to": s.get("to") or ""}


def send_sms(text, to=None, cfg=None):
    """Text message through Twilio or Plivo with the customer's own account. Returns the number sent."""
    import base64
    import urllib.parse
    cfg = cfg or sms_config()
    if not cfg["account"] or not cfg["token"] or not cfg["from"]:
        raise ValueError("Text messages are not set up: add the account ID, auth token and sending number.")
    numbers = [n.strip() for n in str(to or cfg["to"]).replace(";", ",").split(",") if n.strip()]
    if not numbers:
        raise ValueError("No phone numbers to text.")
    auth = "Basic " + base64.b64encode(f"{cfg['account']}:{cfg['token']}".encode()).decode()
    text = text[:600]
    for n in numbers:
        if cfg["provider"] == "plivo":
            req = urllib.request.Request(f"https://api.plivo.com/v1/Account/{urllib.parse.quote(cfg['account'])}/Message/",
                                         data=json.dumps({"src": cfg["from"], "dst": n, "text": text}).encode(),
                                         headers={"Content-Type": "application/json", "Authorization": auth}, method="POST")
        else:
            req = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{urllib.parse.quote(cfg['account'])}/Messages.json",
                                         data=urllib.parse.urlencode({"From": cfg["from"], "To": n, "Body": text}).encode(),
                                         headers={"Content-Type": "application/x-www-form-urlencoded", "Authorization": auth},
                                         method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            raise ValueError(f"{cfg['provider']} refused the message to {n}: HTTP {e.code} {body}")
    return len(numbers)


def send(url, title, detail, severity, server_name=None, link=None):
    """Generic JSON webhook. `text` also works with Slack and Teams incoming webhooks."""
    where = f" on {server_name}" if server_name else ""
    _post_json(url, {"text": f"{_icon(severity)} *{title}*{where}\n{detail}", "title": title, "detail": detail,
                     "severity": severity, "server": server_name, "link": link})


def smtp_config():
    from .security import decrypt_secret
    enc = get_setting("smtp_password_enc")
    return {"host": get_setting("smtp_host", ""), "port": int(get_setting("smtp_port", 587) or 587),
            "user": get_setting("smtp_user", ""), "password": decrypt_secret(enc) if enc else "",
            "from": get_setting("smtp_from", ""), "security": get_setting("smtp_security", "starttls")}


def send_email(to, subject, text, html_body=None, cfg=None):
    cfg = cfg or smtp_config()
    if not cfg["host"] or not cfg["from"]:
        raise ValueError("E-mail is not set up: add an SMTP server and a From address.")
    rcpts = [a.strip() for a in str(to or "").replace(";", ",").split(",") if a.strip()]
    if not rcpts:
        raise ValueError("No e-mail recipients.")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, cfg["from"], ", ".join(rcpts)
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    ctx = ssl.create_default_context()
    if cfg["security"] == "ssl":
        server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=20, context=ctx)
    else:
        server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=20)
    try:
        if cfg["security"] == "starttls":
            server.starttls(context=ctx)
        if cfg["user"]:
            server.login(cfg["user"], cfg["password"])
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def _alert_email(title, detail, severity, server_name, link):
    where = f" on {server_name}" if server_name else ""
    subject = f"[{severity.upper()}] {title}{where}"
    text = f"{title}{where}\n\n{detail}\n" + (f"\n{link}\n" if link else "") + "\n-- CaseFox DB Performance Analyzer"
    color = {"critical": "#c0392b", "warning": "#d68910"}.get(severity, "#2e6fd8")
    body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1d2330'>"
            f"<div style='border-left:4px solid {color};padding:4px 12px'><b>{html.escape(title)}</b>"
            f"{html.escape(where)}<br><span style='color:#555'>{html.escape(detail or '')}</span></div>"
            + (f"<p><a href='{html.escape(link)}'>Open in DB Performance Analyzer</a></p>" if link else "")
            + "<p style='color:#888;font-size:12px'>CaseFox DB Performance Analyzer</p></div>")
    return subject, text, body


CHANNELS = ("email", "slack", "teams", "webhook", "sms")


def channel_wants(c, kind, severity):
    """A channel may narrow what it receives: its own minimum severity and list of event kinds
    (text messages usually only for critical problems)."""
    if RANK.get(severity, 0) < RANK.get(c.get("min_severity") or min_severity(), 1):
        return False
    if kind and not kinds_enabled().get(kind, True):
        return False
    if kind and c.get("kinds") is not None and kind not in c["kinds"]:
        return False
    return True


def deliver(title, detail, severity, server_name=None, link=None, only=None, kind=None):
    """Send to every enabled channel (or just `only`). Returns (sent_to, errors)."""
    ch = channels()
    sent, errors = [], []
    for name in CHANNELS:
        c = ch.get(name) or {}
        if only and name != only:
            continue
        if not only and (not c.get("enabled") or not channel_wants(c, kind, severity)):
            continue
        try:
            if name == "sms":
                where = f" on {server_name}" if server_name else ""
                send_sms(f"[{severity.upper()}] {title}{where}: {(detail or '')[:300]}")
            elif name == "email":
                subject, text, body = _alert_email(title, detail, severity, server_name, link)
                send_email(c.get("to"), subject, text, body)
            elif not c.get("url"):
                raise ValueError("no URL saved")
            elif name == "slack":
                send_slack(c["url"], title, detail, severity, server_name, link)
            elif name == "teams":
                send_teams(c["url"], title, detail, severity, server_name, link)
            else:
                send(c["url"], title, detail, severity, server_name, link)
            sent.append(name)
        except Exception as e:
            errors.append(f"{name}: {e}")
            log.warning("alert via %s failed: %s", name, e)
    return sent, errors


def _link(server_id, tab="health"):
    base = (get_setting("public_url") or "").rstrip("/")
    if not base:
        return None
    return f"{base}/#/servers/{server_id}/{tab}" if server_id else f"{base}/#/"


# ------------------------------------------------------------------ events

def emit(server_id, kind, severity, title, detail="", dedupe_key=None, tab="health", repeat_hours=REPEAT_HOURS,
         background=True):
    """Record an event and send it if its kind and severity are switched on and it wasn't sent
    recently. Returns the event id, or None when it was a repeat."""
    now = utcnow()
    key = f"{server_id}:{kind}:{dedupe_key}" if dedupe_key else None
    with db() as c:
        if key:
            recent = c.execute("SELECT id FROM events WHERE dedupe_key=? AND created_at>=? LIMIT 1",
                               (key, iso(now - timedelta(hours=repeat_hours)))).fetchone()
            if recent:
                return None
        name = None
        if server_id:
            row = c.execute("SELECT name FROM servers WHERE id=?", (server_id,)).fetchone()
            name = row["name"] if row else None
        eid = c.execute("INSERT INTO events(server_id,created_at,kind,severity,title,detail,dedupe_key) VALUES(?,?,?,?,?,?,?)",
                        (server_id, iso(now), kind, severity, title, detail, key)).lastrowid
    ch = channels()
    if not any(c.get("enabled") and channel_wants(c, kind, severity) for c in ch.values()):
        return eid

    def run():
        sent, errors = deliver(title, detail, severity, name, _link(server_id, tab), kind=kind)
        with db() as c:
            c.execute("UPDATE events SET sent_to=?, send_error=? WHERE id=?",
                      (",".join(sent) or None, "; ".join(errors)[:1000] or None, eid))
    if background:
        threading.Thread(target=run, name="dpa-alert", daemon=True).start()
    else:
        run()
    return eid


def notify(server_name, anomaly, server_id=None):
    """Anomalies from health.detect_anomalies (kept for 0.3 callers)."""
    if server_id is None and server_name:
        with db() as c:
            row = c.execute("SELECT id FROM servers WHERE name=?", (server_name,)).fetchone()
            server_id = row["id"] if row else None
    emit(server_id, "anomaly", anomaly["severity"], anomaly["title"], anomaly.get("detail") or "",
         dedupe_key=f"{anomaly.get('metric') or anomaly['title']}:{anomaly['severity']}")


def history(limit=200, server_id=None):
    with db() as c:
        if server_id:
            rows = c.execute("SELECT e.*, s.name AS server_name FROM events e LEFT JOIN servers s ON s.id=e.server_id "
                             "WHERE e.server_id=? ORDER BY e.id DESC LIMIT ?", (server_id, limit)).fetchall()
        else:
            rows = c.execute("SELECT e.*, s.name AS server_name FROM events e LEFT JOIN servers s ON s.id=e.server_id "
                             "ORDER BY e.id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
