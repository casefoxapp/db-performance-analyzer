# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import json
import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import CORS_ORIGINS, VERSION, SCHEDULER_ENABLED, DEFAULT_RETENTION_DAYS
from .storage import db, init_db, iso, utcnow, get_setting, set_setting
from .schemas import (SetupRequest, LoginRequest, ChangePassword, ServerCreate, ServerUpdate, AdvisorRun, AISettings,
                      GeneralSettings, AskRequest, QueryRef, ResetPassword, UserCreate, UserRole)
from .security import hash_password, verify_password, create_token, read_token, encrypt_secret, login_limiter
from .collectors.connections import connect
from .collectors.log_import import parse_mysql_slow_log, parse_postgres_csv, parse_postgres_json
from .advisors import index_advisor
from . import service, health, preflight, tracking, marketplace
from .collectors.own_queries import is_own_query
from .scheduler import scheduler
from .ai import client as ai_client, features as ai

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app):
    init_db()
    index_advisor.mark_interrupted()
    service.purge_own_queries()
    marketplace.register_usage()
    with db() as c:
        marketplace.announce_setup_code(c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0)
    if SCHEDULER_ENABLED and marketplace.state["entitled"]:
        scheduler.start()
    yield
    scheduler.stop()


app = FastAPI(title="Database Performance Analyzer", version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def entitlement_gate(request: Request, call_next):
    """AWS Marketplace: an unsubscribed copy answers only the health and status endpoints."""
    if not marketplace.state["entitled"] and request.url.path.startswith("/api/") \
            and request.url.path not in ("/api/health", "/api/setup/status"):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": marketplace.state["entitlement_error"]}, status_code=403)
    return await call_next(request)


# Requests a read-only (viewer) account may make besides GET: its own password, and looking at a plan.
_VIEWER_ALLOWED = ("/api/auth/login", "/api/setup", "/api/auth/change-password")


@app.middleware("http")
async def role_gate(request: Request, call_next):
    """Viewers can see everything but change nothing (and don't spend AI tokens)."""
    path = request.url.path
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/") and path not in _VIEWER_ALLOWED \
            and not (path.endswith("/queries/explain")):
        auth = request.headers.get("authorization") or ""
        token = auth.split(" ", 1)[1] if auth.startswith("Bearer ") else ""
        if token and not token.startswith("dpa_"):
            try:
                user = read_token(token)
            except Exception:
                user = None  # the endpoint answers 401
            if user:
                from .routes_v4 import user_role
                if user_role(user) != "admin":
                    from fastapi.responses import JSONResponse
                    return JSONResponse({"detail": "Read-only account: ask an administrator to make this change."},
                                        status_code=403)
    return await call_next(request)


from .routes_v4 import router as _v4_router  # noqa: E402
app.include_router(_v4_router)


def current_user(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Authentication required")
    try:
        return read_token(authorization.split(" ", 1)[1])
    except Exception:
        raise HTTPException(401, "Invalid or expired session")


def get_server(server_id):
    s = service.get_server(server_id)
    if not s:
        raise HTTPException(404, "Server not found")
    return s


def public_server(s):
    return {k: s.get(k) for k in ("id", "name", "db_type", "host", "port", "database_name", "username", "created_at",
                                  "enabled", "collect_interval_sec", "ssl_mode", "last_collected_at", "last_error",
                                  "server_version", "environment")}


# ------------------------------------------------------------------ auth

@app.get("/api/health")
def api_health():
    return {"status": "ok", "version": VERSION, "deployment": marketplace.info()["deployment"],
            "entitled": marketplace.state["entitled"]}


@app.get("/api/setup/status")
def setup_status():
    with db() as c:
        count = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    code, hint = marketplace.setup_code() if count == 0 else (None, None)
    return {"setup_required": count == 0, "version": VERSION, "setup_code_required": bool(code), "setup_code_hint": hint,
            "entitlement_error": marketplace.state["entitlement_error"]}


@app.post("/api/setup")
def setup(req: SetupRequest, request: Request):
    client = request.client.host if request.client else "unknown"
    if login_limiter.blocked(client):
        raise HTTPException(429, "Too many failed attempts. Wait a few minutes and try again.")
    with db() as c:
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            raise HTTPException(409, "Administrator already configured")
        if not marketplace.check_code(req.setup_code):
            login_limiter.fail(client)
            raise HTTPException(403, "The setup code is incorrect.")
        c.execute("INSERT INTO users(username,password_hash) VALUES(?,?)", (req.username, hash_password(req.password)))
    return {"success": True, "token": create_token(req.username), "username": req.username}


@app.post("/api/auth/login")
def login(req: LoginRequest, request: Request):
    client = request.client.host if request.client else "unknown"
    if login_limiter.blocked(client):
        raise HTTPException(429, "Too many failed sign-ins. Wait a few minutes and try again.")
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE username=?", (req.username,)).fetchone()
    if not u or not verify_password(req.password, u["password_hash"]):
        login_limiter.fail(client)
        raise HTTPException(401, "Incorrect username or password")
    login_limiter.reset(client)
    return {"token": create_token(req.username), "username": req.username}


@app.get("/api/me")
def me(user=Depends(current_user)):
    from .routes_v4 import user_role
    return {"username": user, "version": VERSION, "role": user_role(user)}


@app.post("/api/auth/change-password")
def change_password(req: ChangePassword, user=Depends(current_user)):
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE username=?", (user,)).fetchone()
        if not u or not verify_password(req.current_password, u["password_hash"]):
            raise HTTPException(400, "Current password is incorrect")
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(req.new_password), u["id"]))
    return {"success": True}


# ------------------------------------------------------------------ servers

def _latest_metrics(c, server_id):
    row = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? ORDER BY id DESC LIMIT 1",
                    (server_id,)).fetchone()
    return (json.loads(row["metrics"]), row["collected_at"]) if row else ({}, None)


@app.get("/api/servers")
def list_servers(user=Depends(current_user)):
    with db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM servers ORDER BY name COLLATE NOCASE")]
        out = []
        for s in rows:
            item = public_server(s)
            item["metrics"], _ = _latest_metrics(c, s["id"])
            item["open_anomalies"] = {r["severity"]: r["n"] for r in c.execute(
                "SELECT severity, COUNT(*) AS n FROM anomalies WHERE server_id=? AND resolved_at IS NULL GROUP BY severity", (s["id"],))}
            out.append(item)
    return out


@app.get("/api/overview")
def overview(user=Depends(current_user)):
    since = iso(utcnow() - timedelta(hours=2))
    with db() as c:
        servers = [dict(r) for r in c.execute("SELECT * FROM servers ORDER BY name COLLATE NOCASE")]
        out = []
        for s in servers:
            item = public_server(s)
            item["metrics"], item["metrics_at"] = _latest_metrics(c, s["id"])
            spark = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                              (s["id"], since)).fetchall()
            series = [json.loads(r["metrics"]) for r in spark]
            item["spark"] = {k: [m.get(k) for m in series] for k in ("throughput", "avg_query_ms", "active_sessions", "cache_hit_pct")}
            item["spark_t"] = [r["collected_at"] for r in spark]
            item["anomalies"] = [dict(r) for r in c.execute(
                "SELECT id, metric, severity, title, detail, first_seen, last_seen FROM anomalies WHERE server_id=? AND resolved_at IS NULL "
                "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, last_seen DESC", (s["id"],))]
            run = c.execute("SELECT result, created_at FROM advisor_runs WHERE server_id=? AND status='done' ORDER BY id DESC LIMIT 1",
                            (s["id"],)).fetchone()
            if run:
                res = json.loads(run["result"])
                recs = res.get("recommendations", [])
                item["advice"] = {"count": len(recs), "high": sum(1 for r in recs if r["impact"] == "high"),
                                  "cleanup": len(res.get("index_cleanup", [])), "at": run["created_at"]}
            else:
                item["advice"] = None
            out.append(item)
    return {"servers": out, "ai_enabled": ai_client.config() is not None, "version": VERSION}


@app.get("/api/meta/metrics")
def meta_metrics(user=Depends(current_user)):
    return health.metric_defs()


@app.post("/api/servers")
def add_server(req: ServerCreate, user=Depends(current_user)):
    with db() as c:
        cur = c.execute("INSERT INTO servers(name,db_type,host,port,database_name,username,encrypted_password,ssl_mode,"
                        "collect_interval_sec,environment,enabled) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (req.name, req.db_type, req.host.strip(), req.port, (req.database_name or "").strip() or None,
                         req.username, encrypt_secret(req.password), req.ssl_mode, req.collect_interval_sec,
                         req.environment, 1 if req.enabled else 0))
        server_id = cur.lastrowid
    if req.enabled:
        scheduler.submit(service.collect_server, server_id, server_id)
    return {"id": server_id, "success": True}


@app.post("/api/servers/preflight")
def preflight_unsaved(req: ServerCreate, user=Depends(current_user)):
    s = req.model_dump()
    s["encrypted_password"] = encrypt_secret(req.password)
    return preflight.run(s)


@app.get("/api/servers/{server_id}")
def server_detail(server_id: int, user=Depends(current_user)):
    return public_server(get_server(server_id))


@app.put("/api/servers/{server_id}")
def update_server(server_id: int, req: ServerUpdate, user=Depends(current_user)):
    get_server(server_id)
    fields = req.model_dump(exclude_unset=True)
    pw = fields.pop("password", None)
    if "enabled" in fields:
        fields["enabled"] = 1 if fields["enabled"] else 0
    if "database_name" in fields:
        fields["database_name"] = (fields["database_name"] or "").strip() or None
    sets = [f"{k}=?" for k in fields]
    vals = list(fields.values())
    if pw:
        sets.append("encrypted_password=?")
        vals.append(encrypt_secret(pw))
    if sets:
        with db() as c:
            c.execute(f"UPDATE servers SET {', '.join(sets)}, last_error=NULL WHERE id=?", (*vals, server_id))
    return {"success": True}


@app.delete("/api/servers/{server_id}")
def delete_server(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        c.execute("DELETE FROM workload_snapshots WHERE server_id=?", (server_id,))
        c.execute("DELETE FROM imports WHERE server_id=?", (server_id,))
        c.execute("DELETE FROM servers WHERE id=?", (server_id,))
    return {"success": True}


@app.post("/api/servers/{server_id}/test")
def test_server(server_id: int, user=Depends(current_user)):
    s = get_server(server_id)
    result = preflight.run(s)
    if result["ok"]:
        try:
            with connect(s) as conn:
                result["query_patterns_found"] = len(service.engine_module(s).collect_queries(conn))
        except Exception as e:
            result["items"].append({"key": "collect", "label": "Collect query statistics", "status": "fail",
                                    "detail": f"{type(e).__name__}: {e}", "fix": None})
            result["ok"] = False
    result["success"] = result["ok"]
    return result


@app.post("/api/servers/{server_id}/collect")
def collect_now(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    try:
        r = service.collect_server(server_id)
    except Exception as e:
        raise HTTPException(400, f"Collection failed: {type(e).__name__}: {e}")
    return {"success": True, "collected_patterns": r["query_patterns"], "collected_at": r["collected_at"]}


# ------------------------------------------------------------------ workload & health

@app.get("/api/servers/{server_id}/workload")
def workload(server_id: int, user=Depends(current_user)):
    """v0.1 shape: current totals per query pattern plus imported log lines."""
    get_server(server_id)
    with db() as c:
        live = c.execute("SELECT 'live' AS source, qkey AS id, query_text, calls, total_ms, "
                         "CASE WHEN calls>0 THEN total_ms/calls END AS mean_ms, rows_examined, rows_returned, last_seen AS collected_at "
                         "FROM query_stats WHERE server_id=? ORDER BY total_ms DESC LIMIT 300", (server_id,)).fetchall()
        logs = c.execute("SELECT source, id, query_text, calls, total_ms, mean_ms, rows_examined, rows_returned, collected_at "
                         "FROM workload_snapshots WHERE server_id=? ORDER BY id DESC LIMIT 200", (server_id,)).fetchall()
    return [dict(r) for r in live] + [dict(r) for r in logs]


@app.get("/api/servers/{server_id}/queries")
def queries(server_id: int, hours: float = 24, limit: int = 200, user=Depends(current_user)):
    get_server(server_id)
    since = iso(utcnow() - timedelta(hours=hours))
    with db() as c:
        rows = c.execute("""
            SELECT s.qkey, s.schema_name, s.query_text, s.sample_text IS NOT NULL AS has_sample, s.first_seen, s.last_seen,
                   s.calls AS total_calls, s.total_ms AS total_ms_all, s.no_index_used AS no_index_all,
                   w.calls, w.total_ms, w.rows_examined, w.rows_returned, w.no_index_used, w.points
            FROM query_stats s JOIN (
                SELECT qkey, SUM(calls) AS calls, SUM(total_ms) AS total_ms, SUM(rows_examined) AS rows_examined,
                       SUM(rows_returned) AS rows_returned, SUM(no_index_used) AS no_index_used, COUNT(*) AS points
                FROM query_deltas WHERE server_id=? AND collected_at>=? GROUP BY qkey) w ON w.qkey=s.qkey
            WHERE s.server_id=? ORDER BY w.total_ms DESC LIMIT ?""", (server_id, since, server_id, limit)).fetchall()
        total = c.execute("SELECT SUM(total_ms) FROM query_deltas WHERE server_id=? AND collected_at>=?",
                          (server_id, since)).fetchone()[0] or 0
        if not rows:  # no deltas yet (first collection): show cumulative totals
            rows = c.execute("""SELECT qkey, schema_name, query_text, sample_text IS NOT NULL AS has_sample, first_seen, last_seen,
                                calls AS total_calls, total_ms AS total_ms_all, no_index_used AS no_index_all, calls, total_ms,
                                rows_examined, rows_returned, no_index_used, 0 AS points
                                FROM query_stats WHERE server_id=? ORDER BY total_ms DESC LIMIT ?""", (server_id, limit)).fetchall()
            total = sum(r["total_ms"] or 0 for r in rows)
    out = []
    for r in rows:
        d = dict(r)
        calls = d["calls"] or 0
        d["mean_ms"] = d["total_ms"] / calls if calls else None
        d["share_pct"] = 100 * (d["total_ms"] or 0) / total if total else 0
        d["rows_examined_per_call"] = d["rows_examined"] / calls if d["rows_examined"] is not None and calls else None
        d["rows_returned_per_call"] = d["rows_returned"] / calls if d["rows_returned"] is not None and calls else None
        out.append(d)
    return {"window_hours": hours, "total_ms": total, "queries": out}


@app.get("/api/servers/{server_id}/queries/history")
def query_history(server_id: int, qkey: str, hours: float = 24, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        rows = c.execute("SELECT collected_at, calls, total_ms, rows_examined, rows_returned FROM query_deltas "
                         "WHERE server_id=? AND qkey=? AND collected_at>=? ORDER BY collected_at",
                         (server_id, qkey, iso(utcnow() - timedelta(hours=hours)))).fetchall()
        q = c.execute("SELECT * FROM query_stats WHERE server_id=? AND qkey=?", (server_id, qkey)).fetchone()
    if not q:
        raise HTTPException(404, "Query not found")
    return {"query": {k: q[k] for k in q.keys() if k != "sample_text"}, "points": [dict(r) for r in rows]}


@app.post("/api/servers/{server_id}/queries/explain")
def explain_query(server_id: int, req: QueryRef, user=Depends(current_user)):
    s = get_server(server_id)
    with db() as c:
        q = c.execute("SELECT * FROM query_stats WHERE server_id=? AND qkey=?", (server_id, req.qkey)).fetchone()
    if not q:
        raise HTTPException(404, "Query not found")
    from .advisors.sql_analysis import statement_kind, prepare_sql
    plan, plan_error = None, None
    if req.use_ai:
        from .routes_v4 import user_role
        if user_role(user) != "admin":
            raise HTTPException(403, "AI explanations are available to administrators.")
    if s["db_type"] == "sqlserver":
        from . import plans as plans_mod
        try:
            with connect(s) as conn:
                plan = plans_mod.explain_pattern(s, conn, q)
            if plan is None:
                plan_error = "Only complete SELECT statements without @parameters are explained."
        except Exception as e:
            plan_error = f"{type(e).__name__}: {e}"
    elif s["db_type"] == "postgresql":
        sql, problem = prepare_sql(q["query_text"], "postgresql")
        if problem or statement_kind(sql) != "select":
            plan_error = "Only complete SELECT statements are explained."
        else:
            try:
                schema = service.latest_schema(server_id) or {}
                with connect(s) as conn:
                    from .collectors import postgresql as pg
                    plan, _ = pg.explain(conn, sql, schema.get("version_num") or 0)
            except Exception as e:
                plan_error = f"{type(e).__name__}: {e}"
    else:
        sample = q["sample_text"]
        if not sample or sample.rstrip().endswith("...") or statement_kind(sample) != "select":
            plan_error = "No complete SELECT sample is available for this pattern (needs MySQL 8.0.14+)."
        else:
            try:
                with connect(s) as conn:
                    from .collectors import mysql as my
                    plan = my.explain(conn, sample, q["schema_name"])
            except Exception as e:
                plan_error = f"{type(e).__name__}: {e}"
    result = {"plan": plan, "plan_error": plan_error, "ai": None, "ai_error": None}
    if req.use_ai:
        try:
            result["ai"] = ai.explain_query(server_id, req.qkey, plan)
        except Exception as e:
            result["ai_error"] = str(e)
    return result


@app.get("/api/servers/{server_id}/impact")
def index_impact(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    return {"items": tracking.impact(server_id)}


@app.get("/api/servers/{server_id}/changes")
def schema_changes(server_id: int, days: int = 90, user=Depends(current_user)):
    get_server(server_id)
    return {"changes": tracking.changes(server_id, days)}


@app.get("/api/servers/{server_id}/storage")
def storage_report(server_id: int, days: int = 90, user=Depends(current_user)):
    s = get_server(server_id)
    return tracking.storage(server_id, service.latest_schema(server_id), s["db_type"], days)


@app.get("/api/servers/{server_id}/compare")
def compare_workload(server_id: int, a_from: str, a_to: str, b_from: str, b_to: str, user=Depends(current_user)):
    get_server(server_id)
    from datetime import datetime
    try:
        for v in (a_from, a_to, b_from, b_to):
            datetime.fromisoformat(v)
    except ValueError:
        raise HTTPException(400, "Times must be ISO 8601, e.g. 2026-12-01T00:00:00+00:00")
    return tracking.compare(server_id, a_from, a_to, b_from, b_to)


@app.get("/api/servers/{server_id}/config-advice")
def config_advice(server_id: int, user=Depends(current_user)):
    s = get_server(server_id)
    from .advisors import config_advisor
    return config_advisor.advise(server_id, s["db_type"], service.latest_schema(server_id))


@app.post("/api/servers/{server_id}/config-advice/ai")
def config_advice_ai(server_id: int, user=Depends(current_user)):
    s = get_server(server_id)
    from .advisors import config_advisor
    adv = config_advisor.advise(server_id, s["db_type"], service.latest_schema(server_id))
    try:
        return ai.review_config(server_id, adv)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/servers/{server_id}/rewrites")
def query_rewrites(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        r = c.execute("SELECT id, created_at, result FROM advisor_runs WHERE server_id=? AND status='done' "
                      "ORDER BY id DESC LIMIT 1", (server_id,)).fetchone()
    if not r:
        return {"run_id": None, "created_at": None, "rewrites": [], "has_run": False}
    res = json.loads(r["result"] or "{}")
    return {"run_id": r["id"], "created_at": r["created_at"], "rewrites": res.get("rewrites"),
            "has_run": True}


@app.get("/api/servers/{server_id}/health")
def health_series(server_id: int, hours: float = 6, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        rows = c.execute("SELECT collected_at, metrics FROM health_samples WHERE server_id=? AND collected_at>=? ORDER BY collected_at",
                         (server_id, iso(utcnow() - timedelta(hours=hours)))).fetchall()
    points = [{"t": r["collected_at"], **json.loads(r["metrics"])} for r in rows]
    step = max(1, len(points) // 720)  # keep charts light: at most ~720 points
    return {"points": points[::step], "defs": health.metric_defs()}


@app.get("/api/servers/{server_id}/anomalies")
def anomalies(server_id: int, hours: float = 168, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        rows = c.execute("SELECT * FROM anomalies WHERE server_id=? AND (resolved_at IS NULL OR last_seen>=?) "
                         "ORDER BY resolved_at IS NOT NULL, last_seen DESC LIMIT 200",
                         (server_id, iso(utcnow() - timedelta(hours=hours)))).fetchall()
    return {"anomalies": [dict(r) for r in rows], "regressions": health.detect_query_regressions(server_id)}


@app.get("/api/servers/{server_id}/activity")
def activity(server_id: int, user=Depends(current_user)):
    s = get_server(server_id)
    try:
        with connect(s) as conn:
            return service.engine_module(s).live_activity(conn)
    except Exception as e:
        raise HTTPException(400, f"Could not read activity: {type(e).__name__}: {e}")


@app.get("/api/servers/{server_id}/schema")
def schema(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    data = service.latest_schema(server_id)
    if not data:
        return {"tables": [], "collected_at": None}
    return data


@app.post("/api/servers/{server_id}/schema/refresh")
def schema_refresh(server_id: int, user=Depends(current_user)):
    s = get_server(server_id)
    try:
        data = service.refresh_schema(s)
    except Exception as e:
        raise HTTPException(400, f"Schema refresh failed: {type(e).__name__}: {e}")
    return {"success": True, "tables": len(data.get("tables", [])), "collected_at": data["collected_at"]}


@app.post("/api/servers/{server_id}/import")
async def import_logs(server_id: int, file: UploadFile = File(...), user=Depends(current_user)):
    s = get_server(server_id)
    name = file.filename or "upload.log"
    if len(name) > 255 or ".." in name or "/" in name or chr(92) in name:
        raise HTTPException(400, "Invalid filename")
    raw = await file.read()
    if len(raw) > 50 * 1024 * 1024:
        raise HTTPException(413, "Maximum upload size is 50 MB")
    try:
        txt = raw.decode("utf-8", errors="replace")
        low = name.lower()
        deadlocks = 0
        if s["db_type"] == "mysql":
            records = parse_mysql_slow_log(txt)
        elif low.endswith(".json") or low.endswith(".jsonl"):
            records = parse_postgres_json(txt)
        else:
            records = parse_postgres_csv(txt)
        if s["db_type"] == "postgresql":
            from .collectors.log_import import parse_postgres_deadlocks
            from . import locks
            deadlocks = locks.record_pg_log_deadlocks(
                server_id, parse_postgres_deadlocks(txt, low.endswith(".json") or low.endswith(".jsonl")))
        now = iso()
        with db() as c:
            import_id = c.execute("INSERT INTO imports(server_id,filename,records_read) VALUES(?,?,?)",
                                  (server_id, name, len(records))).lastrowid
            for r in records:
                q = r.get("query_text") or r.get("query") or r.get("statement") or ""
                if r.get("user") and r["user"] == s["username"] or is_own_query(q):
                    continue  # statements run by this app's monitoring connection
                if isinstance(q, str) and q.strip():
                    secs = r.get("query_time_seconds")
                    ms = float(secs) * 1000 if isinstance(secs, (int, float)) else r.get("duration_ms")
                    c.execute("INSERT INTO workload_snapshots(server_id,collected_at,source,query_text,calls,total_ms,mean_ms,"
                              "rows_examined,rows_returned,metadata) VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (server_id, now, "log_import", q, 1, ms, ms, r.get("rows_examined"), r.get("rows_sent"),
                               json.dumps({"import_id": import_id})))
        return {"success": True, "import_id": import_id, "records_read": len(records), "deadlocks_found": deadlocks}
    except Exception as e:
        raise HTTPException(400, f"Could not parse log: {type(e).__name__}: {e}")


# ------------------------------------------------------------------ index advisor

def _run_row(r):
    d = dict(r)
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    return d


@app.get("/api/servers/{server_id}/index-advice")
def index_advice(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        latest = c.execute("SELECT * FROM advisor_runs WHERE server_id=? ORDER BY id DESC LIMIT 1", (server_id,)).fetchone()
        done = c.execute("SELECT * FROM advisor_runs WHERE server_id=? AND status='done' ORDER BY id DESC LIMIT 1",
                         (server_id,)).fetchone()
    result = _run_row(done)["result"] if done else None
    return {
        "status": latest["status"] if latest else "none",
        "running": bool(latest and latest["status"] == "running"),
        "last_error": latest["error"] if latest and latest["status"] == "error" else None,
        "run_id": done["id"] if done else None, "created_at": done["created_at"] if done else None,
        "recommendations": (result or {}).get("recommendations", []),
        "result": result,
        "ai_available": ai_client.config() is not None,
    }


@app.post("/api/servers/{server_id}/advisor/run")
def advisor_run(server_id: int, req: AdvisorRun, user=Depends(current_user)):
    get_server(server_id)
    if req.use_ai and ai_client.config() is None:
        raise HTTPException(400, "AI is not configured. Add an API key in Settings.")
    return {"run_id": index_advisor.start_run(server_id, req.use_ai)}


@app.get("/api/servers/{server_id}/advisor/runs")
def advisor_runs(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        rows = c.execute("SELECT id, created_at, finished_at, status, error, use_ai FROM advisor_runs WHERE server_id=? "
                         "ORDER BY id DESC LIMIT 30", (server_id,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ AI

def _report_job(report_id, fn, *args):
    try:
        res = fn(*args)
        with db() as c:
            c.execute("UPDATE ai_reports SET status='done', finished_at=?, result=? WHERE id=?",
                      (iso(), json.dumps(res, default=str), report_id))
    except Exception as e:
        with db() as c:
            c.execute("UPDATE ai_reports SET status='error', finished_at=?, error=? WHERE id=?", (iso(), str(e)[:1000], report_id))


@app.post("/api/servers/{server_id}/ai/diagnose")
def ai_diagnose(server_id: int, user=Depends(current_user)):
    get_server(server_id)
    if ai_client.config() is None:
        raise HTTPException(400, "AI is not configured. Add an API key in Settings.")
    with db() as c:
        rid = c.execute("INSERT INTO ai_reports(server_id,kind,created_at,status) VALUES(?,?,?,?)",
                        (server_id, "diagnosis", iso(), "running")).lastrowid
    if not scheduler.submit(_report_job, f"diagnose-{server_id}", rid, ai.diagnose, server_id):
        with db() as c:
            c.execute("UPDATE ai_reports SET status='error', error='A diagnosis is already running' WHERE id=?", (rid,))
    return {"report_id": rid}


@app.get("/api/servers/{server_id}/ai/reports")
def ai_reports(server_id: int, kind: str = "diagnosis", user=Depends(current_user)):
    get_server(server_id)
    with db() as c:
        rows = c.execute("SELECT id, kind, created_at, finished_at, status, error, result FROM ai_reports "
                         "WHERE server_id=? AND kind=? ORDER BY id DESC LIMIT 10", (server_id, kind)).fetchall()
    return [_run_row(r) for r in rows]


@app.post("/api/servers/{server_id}/ai/ask")
def ai_ask(server_id: int, req: AskRequest, user=Depends(current_user)):
    get_server(server_id)
    try:
        return ai.ask(server_id, req.question, req.history)
    except ai_client.AIError as e:
        raise HTTPException(400, str(e))


@app.get("/api/settings/ai")
def get_ai_settings(user=Depends(current_user)):
    from .config import AI_API_KEY, AI_MODEL, AI_BASE_URL
    enc = get_setting("ai_api_key_enc")
    with db() as c:
        usage = c.execute("SELECT COUNT(*) AS calls, SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens, "
                          "SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) AS errors FROM ai_calls WHERE created_at>=?",
                          (iso(utcnow() - timedelta(days=30)),)).fetchone()
        recent = [dict(r) for r in c.execute("SELECT created_at, kind, model, prompt_tokens, completion_tokens, ok, error "
                                             "FROM ai_calls ORDER BY id DESC LIMIT 20")]
    return {"enabled": get_setting("ai_enabled", bool(AI_API_KEY)), "base_url": get_setting("ai_base_url") or AI_BASE_URL,
            "model": get_setting("ai_model") or AI_MODEL, "has_key": bool(enc or AI_API_KEY),
            "key_from_env": bool(AI_API_KEY and not enc),
            "send_query_text": get_setting("ai_send_query_text", True), "auto_review": get_setting("ai_auto_review", False),
            "usage_30d": dict(usage), "recent_calls": recent}


@app.put("/api/settings/ai")
def put_ai_settings(req: AISettings, user=Depends(current_user)):
    set_setting("ai_enabled", req.enabled)
    set_setting("ai_base_url", req.base_url.strip().rstrip("/"))
    set_setting("ai_model", req.model.strip())
    set_setting("ai_send_query_text", req.send_query_text)
    set_setting("ai_auto_review", req.auto_review)
    if req.api_key is not None:
        set_setting("ai_api_key_enc", encrypt_secret(req.api_key.strip()) if req.api_key.strip() else None)
    return {"success": True}


@app.post("/api/settings/ai/test")
def test_ai(user=Depends(current_user)):
    cfg = ai_client.config()
    if not cfg:
        raise HTTPException(400, "AI is turned off or has no API key.")
    try:
        ai_client.test_connection(cfg)
    except ai_client.AIError as e:
        raise HTTPException(400, str(e))
    return {"success": True, "model": cfg["model"]}


@app.get("/api/settings/general")
def get_general(user=Depends(current_user)):
    return {"retention_days": get_setting("retention_days", DEFAULT_RETENTION_DAYS), "auto_advise": get_setting("auto_advise", True),
            "webhook_url": get_setting("webhook_url", ""), "webhook_min_severity": get_setting("webhook_min_severity", "warning"),
            "version": VERSION}


@app.put("/api/settings/general")
def put_general(req: GeneralSettings, user=Depends(current_user)):
    set_setting("retention_days", req.retention_days)
    set_setting("auto_advise", req.auto_advise)
    set_setting("webhook_url", (req.webhook_url or "").strip())
    set_setting("webhook_min_severity", req.webhook_min_severity)
    return {"success": True}


@app.post("/api/settings/webhook/test")
def test_webhook(user=Depends(current_user)):
    from . import alerts
    url = get_setting("webhook_url", "")
    if not url:
        raise HTTPException(400, "Save a webhook URL first.")
    try:
        alerts.send(url, "Test alert from Database Performance Analyzer", "If you can read this, alerts are working.", "info")
    except Exception as e:
        raise HTTPException(400, f"Webhook failed: {e}")
    return {"success": True}


# ------------------------------------------------------------------ users

@app.get("/api/users")
def list_users(user=Depends(current_user)):
    with db() as c:
        return [dict(r) for r in c.execute("SELECT id, username, role FROM users ORDER BY username")]


@app.post("/api/users")
def add_user(req: UserCreate, user=Depends(current_user)):
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (req.username,)).fetchone():
            raise HTTPException(409, "That username already exists")
        c.execute("INSERT INTO users(username,password_hash,role) VALUES(?,?,?)",
                  (req.username, hash_password(req.password), req.role))
    return {"success": True}


@app.put("/api/users/{user_id}/role")
def set_user_role(user_id: int, req: UserRole, user=Depends(current_user)):
    with db() as c:
        row = c.execute("SELECT username, role FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found")
        if req.role != "admin" and row["role"] == "admin" and \
                c.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0] <= 1:
            raise HTTPException(400, "At least one administrator must remain")
        c.execute("UPDATE users SET role=? WHERE id=?", (req.role, user_id))
    return {"success": True}


@app.post("/api/users/{user_id}/password")
def reset_user_password(user_id: int, req: ResetPassword, user=Depends(current_user)):
    with db() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(404, "User not found")
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(req.new_password), user_id))
    return {"success": True}


@app.delete("/api/users/{user_id}")
def delete_user(user_id: int, user=Depends(current_user)):
    with db() as c:
        row = c.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found")
        if row["username"] == user:
            raise HTTPException(400, "You can't delete the account you are signed in with")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] <= 1:
            raise HTTPException(400, "At least one user must remain")
        if c.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()["role"] == "admin" and \
                c.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0] <= 1:
            raise HTTPException(400, "At least one administrator must remain")
        c.execute("DELETE FROM users WHERE id=?", (user_id,))
    return {"success": True}


# ------------------------------------------------------------------ frontend

static_dir = Path(__file__).resolve().parent.parent / "static"
if static_dir.exists():
    app.mount("/assets", StaticFiles(directory=static_dir / "assets", check_dir=False), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "Not found")
        f = (static_dir / path).resolve()
        if path and f.is_file() and static_dir in f.parents:
            return FileResponse(f)
        return FileResponse(static_dir / "index.html")
