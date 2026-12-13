# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Blocking and deadlock history. Lock waits seen at each collection are merged into episodes
(same waiting and blocking session); deadlocks come from the engine's own deadlock report."""
import hashlib
import json
import re
from datetime import timedelta
from .storage import db, iso, utcnow

EPISODE_GAP_MIN = 10  # a wait seen again within this many minutes is the same episode


def record_waits(server_id, waits, now=None):
    now = now or utcnow()
    n = 0
    with db() as c:
        for w in waits or []:
            wid, bid = str(w.get("waiting_id")), str(w.get("blocking_id"))
            ekey = f"{wid}>{bid}"
            wait = float(w.get("wait_seconds") or 0)
            row = c.execute("SELECT id, wait_sec FROM lock_events WHERE server_id=? AND kind='blocking' AND ekey=? AND last_seen>=? "
                            "ORDER BY id DESC LIMIT 1", (server_id, ekey, iso(now - timedelta(minutes=EPISODE_GAP_MIN)))).fetchone()
            if row:
                c.execute("UPDATE lock_events SET last_seen=?, wait_sec=MAX(COALESCE(wait_sec,0), ?), samples=samples+1, "
                          "waiting_query=COALESCE(?, waiting_query), blocking_query=COALESCE(?, blocking_query) WHERE id=?",
                          (iso(now), wait, w.get("waiting_query"), w.get("blocking_query"), row["id"]))
            else:
                c.execute("INSERT INTO lock_events(server_id,kind,ekey,first_seen,last_seen,wait_sec,waiting_query,blocking_query,"
                          "waiting_id,blocking_id,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (server_id, "blocking", ekey, iso(now), iso(now), wait, (w.get("waiting_query") or "")[:2000],
                           (w.get("blocking_query") or "")[:2000], wid, bid,
                           json.dumps({k: v for k, v in w.items() if k not in ("waiting_query", "blocking_query")}, default=str)))
            n += 1
    return n


def record_deadlock(server_id, ekey, when, victim_query=None, other_query=None, detail=None):
    """Store one deadlock (once per ekey) and alert. Returns True when it was new."""
    with db() as c:
        if c.execute("SELECT 1 FROM lock_events WHERE server_id=? AND kind='deadlock' AND ekey=?", (server_id, ekey)).fetchone():
            return False
        c.execute("INSERT INTO lock_events(server_id,kind,ekey,first_seen,last_seen,waiting_query,blocking_query,detail) "
                  "VALUES(?,?,?,?,?,?,?,?)", (server_id, "deadlock", ekey, when, when, (victim_query or "")[:4000],
                                              (other_query or "")[:4000], json.dumps(detail or {}, default=str)[:60000]))
    from .alerts import emit
    emit(server_id, "deadlock", "warning", "Deadlock",
         ("Rolled back: " + (victim_query or "")[:300] if victim_query else "") +
         ("\nOther transaction: " + (other_query or "")[:300] if other_query else "") +
         ("" if victim_query or other_query else (detail or {}).get("note", "")),
         dedupe_key=f"deadlock:{ekey}", tab="locks", repeat_hours=1)
    return True


# ------------------------------------------------------------------ MySQL: SHOW ENGINE INNODB STATUS

_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})", re.M)


def parse_innodb_deadlock(status_text):
    """The LATEST DETECTED DEADLOCK section: time, each transaction's statement, the lock it
    waited for, and which transaction InnoDB rolled back."""
    if not status_text or "LATEST DETECTED DEADLOCK" not in status_text:
        return None
    sec = status_text.split("LATEST DETECTED DEADLOCK", 1)[1]
    sec = re.split(r"\n-{6,}\n(?:TRANSACTIONS|FILE I/O|BUFFER POOL|ROW OPERATIONS)", sec, maxsplit=1)[0]
    m = _TS.search(sec)
    if not m:
        return None
    txs = {}
    # split() with two groups gives [before, num, what, body, num, what, body, ...]
    pieces = re.split(r"\*\*\* \((\d+)\) (TRANSACTION|HOLDS THE LOCK\(S\)|WAITING FOR THIS LOCK TO BE GRANTED):", sec)
    i = 1
    while i + 2 < len(pieces):
        num, what, body = pieces[i], pieces[i + 1], pieces[i + 2]
        t = txs.setdefault(num, {"n": int(num), "query": None, "holds": None, "waits": None})
        if what == "TRANSACTION":
            lines = [ln for ln in body.strip().splitlines() if ln.strip()]
            # the statement follows the "MySQL thread id ..." line
            for k, ln in enumerate(lines):
                if ln.startswith("MySQL thread id"):
                    q = "\n".join(lines[k + 1:]).strip()
                    t["query"] = q.split("\n*** ")[0][:4000] or None
                    break
        elif what.startswith("HOLDS"):
            t["holds"] = _lock_line(body)
        else:
            t["waits"] = _lock_line(body)
        i += 3
    victim = re.search(r"WE ROLL BACK TRANSACTION \((\d+)\)", sec)
    return {"time": m.group(1).replace("T", " "), "transactions": list(txs.values()),
            "victim": int(victim.group(1)) if victim else None, "raw": sec.strip()[:20000]}


def _lock_line(body):
    for ln in body.strip().splitlines():
        if ln.startswith("RECORD LOCKS") or ln.startswith("TABLE LOCK"):
            return ln.strip()[:500]
    return None


def check_mysql(server_id, conn):
    from .collectors.connections import try_fetch
    rows = try_fetch(conn, "SHOW ENGINE INNODB STATUS", default=None)
    if not rows:
        return None
    text = rows[0].get("Status") or ""
    d = parse_innodb_deadlock(text)
    if not d:
        return None
    victim = next((t for t in d["transactions"] if t["n"] == d["victim"]), None)
    other = next((t for t in d["transactions"] if t["n"] != d["victim"]), None)
    # InnoDB keeps only the latest deadlock; its time (server local time) plus statement identifies it
    ekey = hashlib.sha1((d["time"] + ((victim or {}).get("query") or "")).encode()).hexdigest()[:16]
    from .storage import get_state, set_state
    seen = get_state(server_id, "innodb_deadlock_key")
    set_state(server_id, "innodb_deadlock_key", ekey)
    if seen is None or seen == ekey:
        return None  # first look at this server (the report may be old) or nothing new
    record_deadlock(server_id, ekey, iso(utcnow()), (victim or {}).get("query"), (other or {}).get("query"),
                    {"server_time": d["time"], "transactions": d["transactions"], "victim": d["victim"], "raw": d["raw"]})
    return d


# ------------------------------------------------------------------ PostgreSQL: counter only

def check_counter(server_id, prev_raw, raw, engine):
    """PostgreSQL (and SQL Server without the system_health session) only exposes a counter.
    Record one entry per collection in which the counter went up."""
    if not prev_raw or raw.get("deadlocks") is None or prev_raw.get("deadlocks") is None:
        return
    d = raw["deadlocks"] - prev_raw["deadlocks"]
    if d <= 0:
        return
    now = iso()
    note = (f"{int(d)} deadlock(s) since the previous collection. PostgreSQL writes the details (both statements and the "
            f"locks) to its server log: upload the log on the Queries tab to see them here, and set log_lock_waits = on."
            if engine == "postgresql" else f"{int(d)} deadlock(s) since the previous collection.")
    record_deadlock(server_id, f"counter:{now}", now, None, None, {"count": d, "note": note})


def record_pg_log_deadlocks(server_id, entries):
    """Deadlocks found in an uploaded PostgreSQL log; returns how many were new."""
    n = 0
    for d in entries:
        ekey = "log:" + hashlib.sha1(f"{d.get('time')}|{d.get('detail')}".encode()).hexdigest()[:16]
        when = str(d.get("time") or iso())
        if record_deadlock(server_id, ekey, when, d.get("statement"), None,
                           {"server_time": d.get("time"), "note": d.get("detail") or "", "source": "log"}):
            n += 1
    return n


# ------------------------------------------------------------------ SQL Server: system_health

def parse_mssql_deadlock_xml(xml_text):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    dl = root if root.tag == "deadlock" else root.find(".//deadlock")
    if dl is None:
        return None
    victims = {v.get("id") for v in dl.findall("./victim-list/victimProcess")}
    procs = []
    for p in dl.findall("./process-list/process"):
        buf = p.find("./inputbuf")
        procs.append({"id": p.get("id"), "victim": p.get("id") in victims, "spid": p.get("spid"),
                      "login": p.get("loginname"), "host": p.get("hostname"), "wait": p.get("waitresource"),
                      "query": (buf.text or "").strip()[:4000] if buf is not None else None})
    return {"processes": procs}


# ------------------------------------------------------------------ reading

def history(server_id, days=7):
    since = iso(utcnow() - timedelta(days=days))
    with db() as c:
        blocking = [dict(r) for r in c.execute(
            "SELECT id, first_seen, last_seen, wait_sec, samples, waiting_query, blocking_query, waiting_id, blocking_id "
            "FROM lock_events WHERE server_id=? AND kind='blocking' AND last_seen>=? ORDER BY last_seen DESC LIMIT 300",
            (server_id, since))]
        deadlocks = [dict(r) for r in c.execute(
            "SELECT id, first_seen, waiting_query AS victim_query, blocking_query AS other_query, detail "
            "FROM lock_events WHERE server_id=? AND kind='deadlock' AND first_seen>=? ORDER BY first_seen DESC LIMIT 200",
            (server_id, since))]
    for d in deadlocks:
        try:
            d["detail"] = json.loads(d["detail"] or "{}")
        except ValueError:
            d["detail"] = {}
    # who blocks most: group episodes by the blocking statement
    top = {}
    for b in blocking:
        k = (b["blocking_query"] or "(idle in transaction / statement finished)")[:300]
        t = top.setdefault(k, {"blocking_query": k, "episodes": 0, "max_wait_sec": 0.0, "last_seen": b["last_seen"]})
        t["episodes"] += 1
        t["max_wait_sec"] = max(t["max_wait_sec"], b["wait_sec"] or 0)
    per_day = {}
    for b in blocking:
        per_day.setdefault(b["last_seen"][:10], [0, 0])[0] += 1
    for d in deadlocks:
        per_day.setdefault(d["first_seen"][:10], [0, 0])[1] += 1
    return {"blocking": blocking, "deadlocks": deadlocks,
            "top_blockers": sorted(top.values(), key=lambda x: (-x["episodes"], -x["max_wait_sec"]))[:15],
            "per_day": [{"day": k, "blocking": v[0], "deadlocks": v[1]} for k, v in sorted(per_day.items())]}
