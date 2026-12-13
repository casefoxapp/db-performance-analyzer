# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Log file parsers.

MySQL: slow query log text format.
PostgreSQL: csvlog (no header row; the message is column 14) and jsonlog (PG 15+), where
log_min_duration_statement produces messages like "duration: 12.3 ms  statement: SELECT ...".
CSV/JSON files exported by other tools with query/statement/duration columns also work."""
import csv
import io
import json
import re

_DURATION = re.compile(r"duration:\s*([0-9.]+)\s*ms\s+(?:statement|execute [^:]*|bind [^:]*|parse [^:]*):\s*(.*)", re.S)
_STATEMENT = re.compile(r"^(?:statement|execute [^:]*):\s*(.*)", re.S)
PG_CSV_MESSAGE_COL = 13


def _from_pg_message(message):
    if not message:
        return None
    m = _DURATION.match(message.strip())
    if m:
        return {"query_text": m.group(2).strip(), "duration_ms": float(m.group(1))}
    m = _STATEMENT.match(message.strip())
    if m:
        return {"query_text": m.group(1).strip(), "duration_ms": None}
    return None


def _from_generic(rec):
    q = rec.get("query_text") or rec.get("query") or rec.get("statement")
    if not q:
        return _from_pg_message(rec.get("message"))
    dur = rec.get("duration_ms") or rec.get("duration") or rec.get("total_time")
    try:
        dur = float(dur) if dur not in (None, "") else None
    except (TypeError, ValueError):
        dur = None
    return {"query_text": q, "duration_ms": dur}


def parse_postgres_csv(text):
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []
    out = []
    header = [h.strip().lower() for h in rows[0]]
    if "message" in header or "query" in header or "statement" in header or "query_text" in header:
        for r in rows[1:]:
            rec = _from_generic(dict(zip(header, r)))
            if rec:
                out.append(rec)
        return out
    for r in rows:
        if len(r) > PG_CSV_MESSAGE_COL:
            rec = _from_pg_message(r[PG_CSV_MESSAGE_COL])
            if rec:
                out.append(rec)
    return out


def parse_postgres_json(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            r = _from_generic(rec)
            if r:
                out.append(r)
    return out


def parse_postgres_deadlocks(text, is_json=False):
    """'deadlock detected' entries: time, the DETAIL (which process waited for which lock) and the statement."""
    out = []
    if is_json:
        for line in text.splitlines():
            try:
                rec = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(rec, dict) and "deadlock detected" in str(rec.get("message") or "").lower():
                out.append({"time": rec.get("timestamp"), "detail": rec.get("detail"), "statement": rec.get("statement")})
        return out
    for r in csv.reader(io.StringIO(text)):
        if len(r) > PG_CSV_MESSAGE_COL and "deadlock detected" in r[PG_CSV_MESSAGE_COL].lower():
            out.append({"time": r[0], "detail": r[14] if len(r) > 14 else None, "statement": r[19] if len(r) > 19 else None})
    return out


def parse_mysql_slow_log(text):
    chunks = re.split(r"(?=^# Time:|^#\s*User@Host:)", text, flags=re.M)
    parsed = []
    for chunk in chunks:
        if not chunk.strip():
            continue

        def metric(label):
            m = re.search(r"(?m)^#.*?\b" + re.escape(label) + r":\s*([0-9.]+)", chunk)
            return float(m.group(1)) if m else None

        sql = [ln for ln in chunk.splitlines()
               if ln.strip() and not ln.lstrip().startswith("#") and not ln.startswith("SET timestamp=")
               and not re.match(r"^use\s+\S+;\s*$", ln, re.I)]
        query = "\n".join(sql).strip()
        who = re.search(r"(?m)^#\s*User@Host:\s*([^\s\[]+)", chunk)
        if query and not query.startswith(("/usr/", "Tcp port:", "Time ")):
            parsed.append({"query_time_seconds": metric("Query_time"), "lock_time_seconds": metric("Lock_time"),
                           "rows_sent": metric("Rows_sent"), "rows_examined": metric("Rows_examined"), "query_text": query,
                           "user": who.group(1) if who else None})
    return parsed
