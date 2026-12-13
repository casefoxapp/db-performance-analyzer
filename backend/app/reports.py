# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Weekly report e-mail: one section per server comparing the last 7 days with the 7 before."""
import html
import json
import statistics
from datetime import timedelta
from .storage import db, get_setting, set_setting, iso, utcnow
from .config import VERSION


def _avg_metrics(c, server_id, start, end, keys=("throughput", "avg_query_ms", "active_sessions", "cache_hit_pct")):
    vals = {k: [] for k in keys}
    for r in c.execute("SELECT metrics FROM health_samples WHERE server_id=? AND collected_at>=? AND collected_at<?",
                       (server_id, iso(start), iso(end))):
        m = json.loads(r["metrics"])
        for k in keys:
            if isinstance(m.get(k), (int, float)):
                vals[k].append(float(m[k]))
    return {k: (statistics.fmean(v) if v else None) for k, v in vals.items()}


def server_summary(server, now=None, days=7):
    now = now or utcnow()
    start, prev_start = now - timedelta(days=days), now - timedelta(days=2 * days)
    sid = server["id"]
    with db() as c:
        cur, prev = _avg_metrics(c, sid, start, now), _avg_metrics(c, sid, prev_start, start)
        top = [dict(r) for r in c.execute("""
            SELECT d.qkey, s.query_text, SUM(d.calls) AS calls, SUM(d.total_ms) AS total_ms
            FROM query_deltas d JOIN query_stats s ON s.server_id=d.server_id AND s.qkey=d.qkey
            WHERE d.server_id=? AND d.collected_at>=? GROUP BY d.qkey, s.query_text ORDER BY total_ms DESC LIMIT 5""",
                                           (sid, iso(start)))]
        events = {f"{r['kind']}:{r['severity']}": r["n"] for r in c.execute(
            "SELECT kind, severity, COUNT(*) AS n FROM events WHERE server_id=? AND created_at>=? GROUP BY kind, severity",
            (sid, iso(start)))}
        deadlocks = c.execute("SELECT COUNT(*) FROM lock_events WHERE server_id=? AND kind='deadlock' AND first_seen>=?",
                              (sid, iso(start))).fetchone()[0]
        blocking = c.execute("SELECT COUNT(*), MAX(wait_sec) FROM lock_events WHERE server_id=? AND kind='blocking' AND last_seen>=?",
                             (sid, iso(start))).fetchone()
        config_changes = c.execute("SELECT COUNT(*) FROM config_changes WHERE server_id=? AND detected_at>=?",
                                   (sid, iso(start))).fetchone()[0]
        security = {r["severity"]: r["n"] for r in c.execute(
            "SELECT severity, COUNT(*) AS n FROM security_findings WHERE server_id=? AND resolved_at IS NULL GROUP BY severity",
            (sid,))}
        markers = [dict(r) for r in c.execute(
            "SELECT at, title, version FROM markers WHERE (server_id=? OR server_id IS NULL) AND at>=? ORDER BY at", (sid, iso(start)))]
        run = c.execute("SELECT result FROM advisor_runs WHERE server_id=? AND status='done' ORDER BY id DESC LIMIT 1",
                        (sid,)).fetchone()
        sizes = c.execute("""
            SELECT collected_at, SUM(COALESCE(data_bytes,0)+COALESCE(index_bytes,0)) AS bytes FROM table_sizes
            WHERE server_id=? AND collected_at>=? GROUP BY collected_at ORDER BY collected_at""", (sid, iso(prev_start))).fetchall()
    advice = None
    if run:
        res = json.loads(run["result"] or "{}")
        recs = res.get("recommendations", [])
        advice = {"count": len(recs), "high": sum(1 for r in recs if r.get("impact") == "high"),
                  "cleanup": len(res.get("index_cleanup", []))}
    growth = None
    if len(sizes) >= 2:
        before = [s for s in sizes if s["collected_at"] < iso(start)]
        growth = {"start": (before[-1] if before else sizes[0])["bytes"], "end": sizes[-1]["bytes"]}
    from .health import detect_query_regressions
    return {"server": {"id": sid, "name": server["name"], "db_type": server["db_type"], "environment": server.get("environment")},
            "current": cur, "previous": prev, "top_queries": top, "events": events, "deadlocks": deadlocks,
            "blocking": {"episodes": blocking[0], "max_wait_sec": blocking[1]}, "config_changes": config_changes,
            "security": security, "markers": markers, "advice": advice, "growth": growth,
            "regressions": detect_query_regressions(sid, now, limit=5)}


def _pct(a, b):
    if a is None or b in (None, 0):
        return ""
    d = 100.0 * (a - b) / abs(b)
    return f" ({'+' if d >= 0 else ''}{d:.0f}%)"


def _n(v, digits=1):
    if v is None:
        return "—"
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.{digits}f}"


def _bytes(v):
    if v is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(v) < 1024:
            return f"{v:,.1f} {unit}"
        v /= 1024
    return f"{v:,.1f} PB"


def build(now=None):
    now = now or utcnow()
    with db() as c:
        servers = [dict(r) for r in c.execute("SELECT * FROM servers ORDER BY name COLLATE NOCASE")]
    sections = [server_summary(s, now) for s in servers]
    week = f"{(now - timedelta(days=7)).strftime('%d %b')} – {now.strftime('%d %b %Y')}"
    subject = f"Weekly database report, {week}"
    text_lines, parts = [subject, ""], []
    base = (get_setting("public_url") or "").rstrip("/")
    for s in sections:
        cur, prev = s["current"], s["previous"]
        crit = sum(v for k, v in s["events"].items() if k.endswith(":critical"))
        warn = sum(v for k, v in s["events"].items() if k.endswith(":warning"))
        lines = [
            ("Throughput", f"{_n(cur['throughput'])} ops/s{_pct(cur['throughput'], prev['throughput'])}"),
            ("Average query time", f"{_n(cur['avg_query_ms'], 2)} ms{_pct(cur['avg_query_ms'], prev['avg_query_ms'])}"),
            ("Cache hit ratio", f"{_n(cur['cache_hit_pct'], 2)} %"),
            ("Alerts", f"{crit} critical, {warn} warning"),
            ("Deadlocks", str(s["deadlocks"])),
            ("Lock waits recorded", f"{s['blocking']['episodes'] or 0}" + (f", longest {_n(s['blocking']['max_wait_sec'])} s"
                                                                            if s['blocking']['max_wait_sec'] else "")),
            ("Settings changed", str(s["config_changes"])),
            ("Open security findings", ", ".join(f"{v} {k}" for k, v in s["security"].items()) or "none"),
        ]
        if s["advice"]:
            lines.append(("Index suggestions", f"{s['advice']['count']} ({s['advice']['high']} high impact), "
                                               f"{s['advice']['cleanup']} existing to review"))
        if s["growth"]:
            g = s["growth"]
            lines.append(("Size of tracked tables", f"{_bytes(g['end'])} ({'+' if g['end'] >= g['start'] else ''}{_bytes(g['end'] - g['start'])})"))
        if s["markers"]:
            lines.append(("Releases", ", ".join(m["version"] or m["title"] for m in s["markers"])))
        text_lines.append(f"== {s['server']['name']} ({s['server']['db_type']}) ==")
        text_lines += [f"  {k}: {v}" for k, v in lines]
        if s["regressions"]:
            text_lines.append("  Slower queries now:")
            text_lines += [f"    {r['ratio']:.1f}x slower: {r['query_text'][:120]}" for r in s["regressions"]]
        text_lines.append("  Most time spent on:")
        text_lines += [f"    {_n(q['total_ms'] / 1000)} s, {_n(q['calls'], 0)} calls: {(q['query_text'] or '')[:120]}" for q in s["top_queries"]]
        text_lines.append("")
        link = f"{base}/#/servers/{s['server']['id']}/health" if base else None
        rows = "".join(f"<tr><td style='padding:3px 12px 3px 0;color:#555'>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>"
                       for k, v in lines)
        regs = "".join(f"<li><b>{r['ratio']:.1f}× slower</b> <code style='font-size:12px'>{html.escape(r['query_text'][:160])}</code></li>"
                       for r in s["regressions"])
        tops = "".join(f"<li>{_n(q['total_ms'] / 1000)} s · {_n(q['calls'], 0)} calls <code style='font-size:12px'>"
                       f"{html.escape((q['query_text'] or '')[:160])}</code></li>" for q in s["top_queries"])
        parts.append(
            f"<h2 style='font-size:17px;margin:22px 0 6px'>{html.escape(s['server']['name'])} "
            f"<span style='color:#888;font-weight:400;font-size:13px'>{html.escape(s['server']['db_type'])} · "
            f"{html.escape(s['server'].get('environment') or '')}</span></h2><table style='font-size:14px'>{rows}</table>"
            + (f"<p style='margin:10px 0 4px'><b>Slower than usual now</b></p><ul>{regs}</ul>" if regs else "")
            + (f"<p style='margin:10px 0 4px'><b>Most time spent on</b></p><ul>{tops}</ul>" if tops else "")
            + (f"<p><a href='{html.escape(link)}'>Open {html.escape(s['server']['name'])}</a></p>" if link else ""))
    if not sections:
        text_lines.append("No servers are being monitored yet.")
        parts.append("<p>No servers are being monitored yet.</p>")
    text_lines.append(f"-- CaseFox DB Performance Analyzer {VERSION}")
    body = ("<div style='font-family:Segoe UI,Arial,sans-serif;color:#1d2330;max-width:760px'>"
            f"<h1 style='font-size:20px'>{html.escape(subject)}</h1>"
            "<p style='color:#555'>The last 7 days compared with the 7 days before.</p>" + "".join(parts) +
            f"<p style='color:#888;font-size:12px;margin-top:24px'>CaseFox DB Performance Analyzer {VERSION} · "
            "change or stop this e-mail in Settings → Alerts &amp; reports</p></div>")
    return {"subject": subject, "text": "\n".join(text_lines), "html": body, "sections": sections}


def recipients():
    to = get_setting("report_to") or ""
    if not to.strip():
        from .alerts import channels
        to = (channels().get("email") or {}).get("to") or ""
    return to


def send(now=None):
    from .alerts import send_email
    r = build(now)
    send_email(recipients(), r["subject"], r["text"], r["html"])
    set_setting("report_last_sent", iso(now or utcnow()))
    return r


def due(now=None):
    """True once a week at the chosen weekday and hour (UTC)."""
    if not get_setting("report_enabled", False):
        return False
    now = now or utcnow()
    if now.weekday() != int(get_setting("report_day", 0)) or now.hour < int(get_setting("report_hour", 7)):
        return False
    last = get_setting("report_last_sent")
    return not last or last < iso(now - timedelta(days=6))
