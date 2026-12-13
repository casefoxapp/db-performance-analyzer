# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""What changed between two schema inventories, table size history, and before/after impact of
indexes that appeared on a server (whether or not they came from the Index Advisor)."""
import json
import re
from datetime import datetime, timedelta
from .storage import db, iso, utcnow

MIN_AFTER_CALLS = 20
MIN_AFTER_HOURS = 1.0


def _tables(data):
    return {(t["schema"].lower(), t["name"].lower()): t for t in (data or {}).get("tables", [])}


def _schemas(data):
    if data.get("schemas"):
        return {s.lower() for s in data["schemas"]}
    return {t["schema"].lower() for t in data.get("tables", [])}


def _plain(col):
    return re.sub(r"\(\d+\)$", "", str(col)).lower()


def diff(prev, cur):
    """List of changes from prev to cur. Only schemas present in both are compared, so a schema
    that starts or stops being monitored doesn't look like added or dropped tables."""
    out = []
    both = _schemas(prev) & _schemas(cur)
    pt, ct = _tables(prev), _tables(cur)
    for key in sorted(set(pt) | set(ct)):
        if key[0] not in both:
            continue
        a, b = pt.get(key), ct.get(key)
        if a is None:
            out.append({"kind": "table_added", "schema": b["schema"], "table": b["name"], "object": b["name"],
                        "detail": f"{len(b.get('columns', []))} columns"})
            for i in b.get("indexes", []):
                if not i.get("primary"):
                    out.append({"kind": "index_added", "schema": b["schema"], "table": b["name"], "object": i["name"],
                                "detail": ", ".join(i.get("columns", [])), "columns": i.get("columns", [])})
            continue
        if b is None:
            out.append({"kind": "table_dropped", "schema": a["schema"], "table": a["name"], "object": a["name"], "detail": ""})
            continue
        ac = {c["name"].lower(): c for c in a.get("columns", [])}
        bc = {c["name"].lower(): c for c in b.get("columns", [])}
        for n in bc.keys() - ac.keys():
            out.append({"kind": "column_added", "schema": b["schema"], "table": b["name"], "object": bc[n]["name"],
                        "detail": bc[n].get("type") or ""})
        for n in ac.keys() - bc.keys():
            out.append({"kind": "column_dropped", "schema": b["schema"], "table": b["name"], "object": ac[n]["name"], "detail": ""})
        for n in ac.keys() & bc.keys():
            if (ac[n].get("type") or "").lower() != (bc[n].get("type") or "").lower():
                out.append({"kind": "column_changed", "schema": b["schema"], "table": b["name"], "object": bc[n]["name"],
                            "detail": f"{ac[n].get('type')} -> {bc[n].get('type')}"})
        ai = {i["name"].lower(): i for i in a.get("indexes", [])}
        bi = {i["name"].lower(): i for i in b.get("indexes", [])}
        for n in bi.keys() - ai.keys():
            out.append({"kind": "index_added", "schema": b["schema"], "table": b["name"], "object": bi[n]["name"],
                        "detail": ", ".join(bi[n].get("columns", [])), "columns": bi[n].get("columns", [])})
        for n in ai.keys() - bi.keys():
            out.append({"kind": "index_dropped", "schema": b["schema"], "table": b["name"], "object": ai[n]["name"],
                        "detail": ", ".join(ai[n].get("columns", []))})
        for n in ai.keys() & bi.keys():
            if [_plain(c) for c in ai[n].get("columns", [])] != [_plain(c) for c in bi[n].get("columns", [])]:
                out.append({"kind": "index_changed", "schema": b["schema"], "table": b["name"], "object": bi[n]["name"],
                            "detail": f"({', '.join(ai[n].get('columns', []))}) -> ({', '.join(bi[n].get('columns', []))})",
                            "columns": bi[n].get("columns", [])})
    return out


def _matching_suggestion(c, server_id, schema, table, columns, before):
    cols = [_plain(x) for x in columns]
    rows = c.execute("SELECT id, created_at, result FROM advisor_runs WHERE server_id=? AND status='done' AND created_at<=? "
                     "ORDER BY id DESC LIMIT 10", (server_id, before)).fetchall()
    for r in rows:
        try:
            res = json.loads(r["result"] or "{}")
        except ValueError:
            continue
        for rec in res.get("recommendations", []):
            if rec.get("table", "").lower() != table.lower() or rec.get("schema", "").lower() != schema.lower():
                continue
            rc = [x.lower() for x in rec.get("columns", [])]
            if rc and cols[:len(rc)] == rc:
                return {"run_id": r["id"], "suggested_at": r["created_at"], "columns": rec.get("columns"),
                        "ddl": rec.get("ddl"), "workload_share_pct": rec.get("workload_share_pct"),
                        "query_keys": rec.get("query_keys", [])}
    return None


def _queries_on_table(c, server_id, table, columns):
    """Query patterns that mention the table and the index's first column."""
    first = _plain(columns[0]) if columns else None
    tre = re.compile(r"\b" + re.escape(table.lower()) + r"\b")
    keys = []
    for r in c.execute("SELECT qkey, query_text FROM query_stats WHERE server_id=? ORDER BY total_ms DESC LIMIT 3000",
                       (server_id,)).fetchall():
        text = (r["query_text"] or "").lower()
        if tre.search(text) and (not first or re.search(r"\b" + re.escape(first) + r"\b", text)):
            keys.append(r["qkey"])
            if len(keys) >= 40:
                break
    return keys


def record_snapshot(server_id, prev, cur):
    """Called after each schema refresh: store table sizes, log changes, start tracking new indexes."""
    now = cur.get("collected_at") or iso()
    with db() as c:
        sized = sorted(cur.get("tables", []), key=lambda t: -((t.get("data_bytes") or 0) + (t.get("index_bytes") or 0)))[:500]
        c.executemany("INSERT INTO table_sizes(server_id,collected_at,schema_name,table_name,rows,data_bytes,index_bytes) "
                      "VALUES(?,?,?,?,?,?,?)", [(server_id, now, t["schema"], t["name"], t.get("rows"), t.get("data_bytes"),
                                                 t.get("index_bytes")) for t in sized])
        if not prev:
            return []
        changes = diff(prev, cur)
        prev_at = prev.get("collected_at")
        for ch in changes:
            c.execute("INSERT INTO schema_changes(server_id,detected_at,previous_at,kind,schema_name,table_name,object_name,detail) "
                      "VALUES(?,?,?,?,?,?,?,?)", (server_id, now, prev_at, ch["kind"], ch["schema"], ch["table"],
                                                  ch["object"], ch["detail"]))
            if ch["kind"] in ("index_added", "index_changed") and ch.get("columns"):
                sugg = _matching_suggestion(c, server_id, ch["schema"], ch["table"], ch["columns"], now)
                keys = (sugg or {}).get("query_keys") or _queries_on_table(c, server_id, ch["table"], ch["columns"])
                c.execute("INSERT INTO index_tracking(server_id,detected_at,previous_at,schema_name,table_name,index_name,"
                          "columns,query_keys,suggestion) VALUES(?,?,?,?,?,?,?,?,?)",
                          (server_id, now, prev_at, ch["schema"], ch["table"], ch["object"], json.dumps(ch["columns"]),
                           json.dumps(keys), json.dumps(sugg) if sugg else None))
    return changes


def _window(c, server_id, keys, start, end):
    if not keys:
        return {}
    ph = ",".join("?" * len(keys))
    rows = c.execute(f"SELECT qkey, SUM(calls) AS calls, SUM(total_ms) AS total_ms, SUM(rows_examined) AS ex "
                     f"FROM query_deltas WHERE server_id=? AND collected_at>? AND collected_at<=? AND qkey IN ({ph}) "
                     f"GROUP BY qkey", (server_id, start, end, *keys)).fetchall()
    return {r["qkey"]: dict(r) for r in rows}


def _sum(d, k):
    return sum((v.get(k) or 0) for v in d.values())


def impact(server_id):
    """Before/after numbers for every tracked index, newest first."""
    now = utcnow()
    with db() as c:
        rows = c.execute("SELECT * FROM index_tracking WHERE server_id=? ORDER BY id DESC LIMIT 50", (server_id,)).fetchall()
        texts = {}
        out = []
        for r in rows:
            keys = json.loads(r["query_keys"] or "[]")
            detected = datetime.fromisoformat(r["detected_at"])
            cut = datetime.fromisoformat(r["previous_at"]) if r["previous_at"] else detected
            before = _window(c, server_id, keys, iso(cut - timedelta(days=7)), iso(cut))
            after = _window(c, server_id, keys, iso(detected), iso(now))
            before_hours = max((cut - (cut - timedelta(days=7))).total_seconds() / 3600, 1)
            first_before = c.execute("SELECT MIN(collected_at) AS m FROM query_deltas WHERE server_id=? AND collected_at>?",
                                     (server_id, iso(cut - timedelta(days=7)))).fetchone()["m"]
            if first_before and first_before < iso(cut):
                before_hours = max((cut - datetime.fromisoformat(first_before)).total_seconds() / 3600, 0.25)
            after_hours = max((now - detected).total_seconds() / 3600, 0.0)
            b_calls, b_ms, a_calls, a_ms = _sum(before, "calls"), _sum(before, "total_ms"), _sum(after, "calls"), _sum(after, "total_ms")
            b_mean = b_ms / b_calls if b_calls else None
            a_mean = a_ms / a_calls if a_calls else None
            if not b_calls:
                status, change = "no_baseline", None
            elif a_calls < MIN_AFTER_CALLS or after_hours < MIN_AFTER_HOURS:
                status, change = "measuring", None
            else:
                change = 100.0 * (a_mean - b_mean) / b_mean if b_mean else None
                status = "improved" if change is not None and change <= -20 else "worse" if change is not None and change >= 20 \
                    else "no_change"
            per_query = []
            for k in keys:
                bq, aq = before.get(k), after.get(k)
                if not bq and not aq:
                    continue
                if k not in texts:
                    t = c.execute("SELECT query_text FROM query_stats WHERE server_id=? AND qkey=?", (server_id, k)).fetchone()
                    texts[k] = (t["query_text"] or "")[:600] if t else ""
                bm = bq["total_ms"] / bq["calls"] if bq and bq["calls"] else None
                am = aq["total_ms"] / aq["calls"] if aq and aq["calls"] else None
                per_query.append({"qkey": k, "text": texts[k], "before_mean_ms": bm, "after_mean_ms": am,
                                  "before_calls": bq["calls"] if bq else 0, "after_calls": aq["calls"] if aq else 0,
                                  "change_pct": 100.0 * (am - bm) / bm if bm and am is not None else None})
            per_query.sort(key=lambda x: -((x["before_mean_ms"] or 0) * (x["before_calls"] or 0)))
            out.append({
                "id": r["id"], "detected_at": r["detected_at"], "created_between": [r["previous_at"], r["detected_at"]],
                "schema": r["schema_name"], "table": r["table_name"], "index": r["index_name"],
                "columns": json.loads(r["columns"] or "[]"), "suggestion": json.loads(r["suggestion"]) if r["suggestion"] else None,
                "status": status, "change_pct": change,
                "before": {"calls": b_calls, "total_ms": b_ms, "mean_ms": b_mean, "hours": before_hours,
                           "ms_per_hour": b_ms / before_hours if before_hours else None},
                "after": {"calls": a_calls, "total_ms": a_ms, "mean_ms": a_mean, "hours": after_hours,
                          "ms_per_hour": a_ms / after_hours if after_hours else None},
                "queries": per_query[:15],
            })
    return out


def changes(server_id, days=90):
    since = iso(utcnow() - timedelta(days=days))
    with db() as c:
        rows = c.execute("SELECT * FROM schema_changes WHERE server_id=? AND detected_at>=? ORDER BY id DESC LIMIT 500",
                         (server_id, since)).fetchall()
    return [dict(r) for r in rows]


def storage(server_id, latest_schema, engine, days=90):
    """Size history per table and for the whole set, growth rates, forecasts, bloat/fragmentation."""
    since = iso(utcnow() - timedelta(days=days))
    with db() as c:
        rows = c.execute("SELECT collected_at, schema_name, table_name, rows, data_bytes, index_bytes FROM table_sizes "
                         "WHERE server_id=? AND collected_at>=? ORDER BY collected_at", (server_id, since)).fetchall()
    series, per_table = {}, {}
    for r in rows:
        size = (r["data_bytes"] or 0) + (r["index_bytes"] or 0)
        series[r["collected_at"]] = series.get(r["collected_at"], 0) + size
        per_table.setdefault((r["schema_name"], r["table_name"]), []).append((r["collected_at"], size, r["rows"] or 0))
    total_series = [{"t": t, "v": v} for t, v in sorted(series.items())]

    def rate(points):
        if len(points) < 2:
            return None, None
        t0, s0, r0 = points[0]
        t1, s1, r1 = points[-1]
        d = (datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds() / 86400
        if d < 0.2:
            return None, None
        return (s1 - s0) / d, (r1 - r0) / d

    tables = []
    for (schema, name), pts in per_table.items():
        bpd, rpd = rate(pts)
        tables.append({"schema": schema, "table": name, "size_bytes": pts[-1][1], "rows": pts[-1][2],
                       "growth_bytes_per_day": bpd, "growth_rows_per_day": rpd, "points": len(pts)})
    tables.sort(key=lambda t: -(t["growth_bytes_per_day"] or 0))
    total_rate, _ = rate([(p["t"], p["v"], 0) for p in total_series])
    current = total_series[-1]["v"] if total_series else None
    forecast = None
    if current is not None and total_rate is not None:
        forecast = {"per_day": total_rate, "in_30_days": current + 30 * total_rate, "in_90_days": current + 90 * total_rate,
                    "in_365_days": current + 365 * total_rate}

    health = []
    for t in (latest_schema or {}).get("tables", []):
        st = t.get("stats") or {}
        size = (t.get("data_bytes") or 0) + (t.get("index_bytes") or 0)
        if engine == "postgresql":
            live, dead = st.get("n_live_tup") or 0, st.get("n_dead_tup") or 0
            if dead >= 10000 and dead / max(live + dead, 1) >= 0.2:
                pct = 100.0 * dead / (live + dead)
                health.append({"schema": t["schema"], "table": t["name"], "kind": "dead_rows", "severity": "warning" if pct < 50 else "critical",
                               "title": f"{pct:.0f}% dead rows ({int(dead):,})", "size_bytes": size,
                               "detail": f"Last autovacuum: {st.get('last_autovacuum') or 'never'}. Dead rows waste space and "
                                         f"slow scans until vacuum reclaims them.",
                               "sql": f'VACUUM (ANALYZE, VERBOSE) "{t["schema"]}"."{t["name"]}";\n'
                                      f'-- if this keeps happening, vacuum this table sooner:\n'
                                      f'ALTER TABLE "{t["schema"]}"."{t["name"]}" SET (autovacuum_vacuum_scale_factor = 0.02);'})
            if not st.get("last_autoanalyze") and not st.get("last_analyze") and (t.get("rows") or 0) > 10000:
                health.append({"schema": t["schema"], "table": t["name"], "kind": "never_analyzed", "severity": "info",
                               "title": "Statistics never gathered", "size_bytes": size,
                               "detail": "The planner is guessing row counts for this table.",
                               "sql": f'ANALYZE "{t["schema"]}"."{t["name"]}";'})
        else:
            free = st.get("data_free") or 0
            if free >= 100 * 1024 * 1024 and free / max(size + free, 1) >= 0.2:
                pct = 100.0 * free / (size + free)
                health.append({"schema": t["schema"], "table": t["name"], "kind": "fragmented", "severity": "info",
                               "title": f"{pct:.0f}% free space inside the table ({free / 1048576:,.0f} MB)", "size_bytes": size,
                               "detail": "Space left by deleted rows. A rebuild returns it to the file system; it rewrites "
                                         "the whole table, so run it in a quiet period.",
                               "sql": f"ALTER TABLE `{t['schema']}`.`{t['name']}` ENGINE=InnoDB, ALGORITHM=INPLACE, LOCK=NONE;"})
    health.sort(key=lambda h: ({"critical": 0, "warning": 1, "info": 2}[h["severity"]], -h["size_bytes"]))
    return {"total": total_series, "current_bytes": current, "forecast": forecast, "tables": tables[:100],
            "health": health[:100], "history_days": days}


def compare(server_id, a_from, a_to, b_from, b_to, limit=100):
    """Workload in window A vs window B, per query pattern and in total."""
    def agg(c, start, end):
        rows = c.execute("SELECT qkey, SUM(calls) AS calls, SUM(total_ms) AS total_ms, SUM(rows_examined) AS ex "
                         "FROM query_deltas WHERE server_id=? AND collected_at>? AND collected_at<=? GROUP BY qkey",
                         (server_id, start, end)).fetchall()
        return {r["qkey"]: dict(r) for r in rows}

    def hours(a, b):
        return max((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600, 1 / 60)

    ha, hb = hours(a_from, a_to), hours(b_from, b_to)
    with db() as c:
        A, B = agg(c, a_from, a_to), agg(c, b_from, b_to)
        keys = set(A) | set(B)
        texts = {}
        if keys:
            for r in c.execute("SELECT qkey, query_text FROM query_stats WHERE server_id=?", (server_id,)).fetchall():
                if r["qkey"] in keys:
                    texts[r["qkey"]] = (r["query_text"] or "")[:800]
        metrics = {}
        for label, (s, e) in (("a", (a_from, a_to)), ("b", (b_from, b_to))):
            sums, counts = {}, {}
            for r in c.execute("SELECT metrics FROM health_samples WHERE server_id=? AND collected_at>? AND collected_at<=?",
                               (server_id, s, e)).fetchall():
                for k, v in json.loads(r["metrics"]).items():
                    if isinstance(v, (int, float)):
                        sums[k] = sums.get(k, 0) + v
                        counts[k] = counts.get(k, 0) + 1
            metrics[label] = {k: sums[k] / counts[k] for k in sums}
    out = []
    for k in keys:
        a, b = A.get(k), B.get(k)
        am = a["total_ms"] / a["calls"] if a and a["calls"] else None
        bm = b["total_ms"] / b["calls"] if b and b["calls"] else None
        a_rate = (a["total_ms"] if a else 0) / ha
        b_rate = (b["total_ms"] if b else 0) / hb
        kind = "new" if not a else "gone" if not b else (
            "slower" if am and bm and bm >= am * 1.3 else "faster" if am and bm and bm <= am * 0.77 else "similar")
        out.append({"qkey": k, "text": texts.get(k, ""), "kind": kind,
                    "a": {"calls": a["calls"] if a else 0, "mean_ms": am, "ms_per_hour": a_rate,
                          "calls_per_hour": (a["calls"] if a else 0) / ha},
                    "b": {"calls": b["calls"] if b else 0, "mean_ms": bm, "ms_per_hour": b_rate,
                          "calls_per_hour": (b["calls"] if b else 0) / hb},
                    "mean_change_pct": 100.0 * (bm - am) / am if am and bm is not None else None,
                    "load_change_ms_per_hour": b_rate - a_rate})
    out.sort(key=lambda x: -abs(x["load_change_ms_per_hour"]))
    tot = lambda d: (sum(v["total_ms"] or 0 for v in d.values()), sum(v["calls"] or 0 for v in d.values()))
    (ams, acalls), (bms, bcalls) = tot(A), tot(B)
    return {"a": {"from": a_from, "to": a_to, "hours": ha, "total_ms": ams, "calls": acalls, "ms_per_hour": ams / ha,
                  "calls_per_hour": acalls / ha, "mean_ms": ams / acalls if acalls else None, "metrics": metrics["a"]},
            "b": {"from": b_from, "to": b_to, "hours": hb, "total_ms": bms, "calls": bcalls, "ms_per_hour": bms / hb,
                  "calls_per_hour": bcalls / hb, "mean_ms": bms / bcalls if bcalls else None, "metrics": metrics["b"]},
            "counts": {k: sum(1 for x in out if x["kind"] == k) for k in ("slower", "faster", "new", "gone", "similar")},
            "queries": out[:limit]}
