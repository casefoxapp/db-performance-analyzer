# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Connection and permission checklist shown when adding or testing a server, with the exact
SQL a DBA needs to run to fix each problem."""
from .collectors.connections import connect, try_fetch


def _item(key, label, status, detail="", fix=None):
    return {"key": key, "label": label, "status": status, "detail": detail, "fix": fix}


def run(server):
    items = []
    try:
        with connect(server) as conn:
            if server["db_type"] == "mysql":
                items += _mysql(conn, server)
            elif server["db_type"] == "sqlserver":
                items += _mssql(conn, server)
            else:
                items += _pg(conn, server)
    except Exception as e:
        items.append(_item("connect", "Connect to the server", "fail", f"{type(e).__name__}: {e}",
                           "Check host, port, user and password. From inside Docker, 'localhost' is the container itself: "
                           "use host.docker.internal or the server's real address."))
    ok = all(i["status"] != "fail" for i in items)
    return {"ok": ok, "items": items}


def _mysql(conn, server):
    items = []
    v = try_fetch(conn, "SELECT VERSION() AS v", default=[{"v": "(unknown version)"}])[0]["v"]
    items.append(_item("connect", "Connect to the server", "ok", f"MySQL {v}"))
    user = server["username"]
    ps = try_fetch(conn, "SHOW GLOBAL VARIABLES LIKE 'performance_schema'", default=[])
    if not ps or ps[0]["Value"] != "ON":
        items.append(_item("ps", "Performance Schema enabled", "fail", "performance_schema is OFF.",
                           "Add performance_schema=ON under [mysqld] in my.cnf and restart MySQL."))
    else:
        items.append(_item("ps", "Performance Schema enabled", "ok"))
    cons = try_fetch(conn, "SELECT ENABLED FROM performance_schema.setup_consumers WHERE NAME='statements_digest'", default=None)
    if cons is None:
        items.append(_item("digest_read", "Read statement statistics", "fail", "Can't read performance_schema.",
                           f"GRANT SELECT ON performance_schema.* TO '{user}'@'%';"))
    elif cons and cons[0]["ENABLED"] != "YES":
        items.append(_item("digest", "Statement digests collected", "fail", "The statements_digest consumer is disabled.",
                           "UPDATE performance_schema.setup_consumers SET ENABLED='YES' WHERE NAME='statements_digest';"))
    else:
        n = try_fetch(conn, "SELECT COUNT(*) AS n FROM performance_schema.events_statements_summary_by_digest", default=None)
        if n is None:
            items.append(_item("digest_read", "Read statement statistics", "fail", "",
                               f"GRANT SELECT ON performance_schema.* TO '{user}'@'%';"))
        else:
            items.append(_item("digest_read", "Read statement statistics", "ok", f"{n[0]['n']} query patterns recorded"))
    sample = try_fetch(conn, "SELECT QUERY_SAMPLE_TEXT FROM performance_schema.events_statements_summary_by_digest LIMIT 1", default=None)
    items.append(_item("sample", "Query samples for EXPLAIN validation", "ok" if sample is not None else "warn",
                       "" if sample is not None else "Needs MySQL 8.0.14 or later; index suggestions won't be checked with EXPLAIN."))
    grants = " ".join(str(list(r.values())[0]) for r in try_fetch(conn, "SHOW GRANTS", default=[])).upper()
    has_all = "ALL PRIVILEGES ON *.*" in grants
    if has_all or "SUPER" in grants:
        items.append(_item("least_priv", "Least-privilege monitoring account", "warn",
                           "This account has broad privileges. Use a dedicated read-only monitoring user.",
                           _mysql_user_sql(user)))
    items.append(_item("process", "See other sessions (live activity)", "ok" if has_all or "PROCESS" in grants else "warn",
                       "" if has_all or "PROCESS" in grants else "Without PROCESS only this user's sessions are visible.",
                       None if has_all or "PROCESS" in grants else f"GRANT PROCESS ON *.* TO '{user}'@'%';"))
    items.append(_item("select", "Read table metadata and EXPLAIN queries",
                       "ok" if has_all or "SELECT ON *.*" in grants else "warn",
                       "" if has_all or "SELECT ON *.*" in grants else "EXPLAIN needs SELECT on the application schemas.",
                       None if has_all or "SELECT ON *.*" in grants else f"GRANT SELECT ON your_app_db.* TO '{user}'@'%';"))
    repl = "REPLICATION CLIENT" in grants or "REPLICATION SLAVE ADMIN" in grants or has_all
    items.append(_item("replication", "Replication lag (optional)", "ok" if repl else "warn",
                       "" if repl else "Needed only on replicas.", None if repl else f"GRANT REPLICATION CLIENT ON *.* TO '{user}'@'%';"))
    inst = try_fetch(conn, "SELECT INSTRUMENTED FROM performance_schema.threads WHERE PROCESSLIST_ID = CONNECTION_ID()", default=None)
    quiet = bool(inst) and inst[0]["INSTRUMENTED"] == "NO"
    items.append(_item("own_queries", "This app's queries kept out of the statistics", "ok" if quiet else "warn",
                       "Statements from this user aren't recorded." if quiet else
                       "The app filters its own monitoring queries out, but MySQL still records them. Optional: stop recording them "
                       "at the source. Run as an administrator; it lasts until MySQL restarts (add it to an init_file to keep it).",
                       None if quiet else _mysql_quiet_sql(user)))
    return items


def _mysql_quiet_sql(user):
    return (f"INSERT INTO performance_schema.setup_actors (HOST, USER, ROLE, ENABLED, HISTORY) "
            f"VALUES ('%', '{user}', '%', 'NO', 'NO');")


def _mysql_user_sql(user="dpa_monitor"):
    return (f"CREATE USER '{user}'@'%' IDENTIFIED BY 'choose-a-strong-password';\n"
            f"GRANT SELECT ON performance_schema.* TO '{user}'@'%';\n"
            f"GRANT PROCESS, REPLICATION CLIENT ON *.* TO '{user}'@'%';\n"
            f"GRANT SELECT ON your_app_db.* TO '{user}'@'%';  -- for EXPLAIN and table statistics\n"
            f"-- Optional: don't record this app's own statements (lasts until restart)\n" + _mysql_quiet_sql(user))


def _pg(conn, server):
    items = []
    info = try_fetch(conn, "SELECT current_setting('server_version') AS v, current_setting('server_version_num')::int AS n, "
                           "current_setting('shared_preload_libraries') AS libs, "
                           "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS su")[0]
    items.append(_item("connect", "Connect to the server", "ok", f"PostgreSQL {info['v']}"))
    user = server["username"]
    if "pg_stat_statements" not in (info["libs"] or ""):
        items.append(_item("preload", "pg_stat_statements loaded", "fail", "Not in shared_preload_libraries.",
                           "ALTER SYSTEM SET shared_preload_libraries = 'pg_stat_statements';  -- then restart PostgreSQL"))
    else:
        items.append(_item("preload", "pg_stat_statements loaded", "ok"))
    ext = try_fetch(conn, "SELECT extversion FROM pg_extension WHERE extname='pg_stat_statements'", default=[])
    items.append(_item("extension", f"pg_stat_statements installed in {server.get('database_name') or 'postgres'}",
                       "ok" if ext else "fail", "" if ext else "",
                       None if ext else "CREATE EXTENSION IF NOT EXISTS pg_stat_statements;"))
    stats = try_fetch(conn, "SELECT pg_has_role(current_user, 'pg_read_all_stats', 'USAGE') AS ok", default=[{"ok": False}])
    full = info["su"] or stats[0]["ok"]
    items.append(_item("read_all_stats", "See all users' queries", "ok" if full else "warn",
                       "" if full else "Without pg_read_all_stats, other users' query text shows as <insufficient privilege>.",
                       None if full else f"GRANT pg_monitor TO {user};"))
    if info["su"]:
        items.append(_item("least_priv", "Least-privilege monitoring account", "warn",
                           "This is a superuser. Use a dedicated monitoring role.", _pg_user_sql()))
    hypo = try_fetch(conn, "SELECT extversion FROM pg_extension WHERE extname='hypopg'", default=[])
    avail = try_fetch(conn, "SELECT 1 FROM pg_available_extensions WHERE name='hypopg'", default=[])
    items.append(_item("hypopg", "hypopg (what-if index testing)", "ok" if hypo else "warn",
                       f"version {hypo[0]['extversion']}" if hypo else
                       ("Available but not installed." if avail else "Not available on this server.") +
                       " With hypopg, suggestions are tested against the planner before you create them.",
                       None if hypo else ("CREATE EXTENSION hypopg;" if avail else
                                          "Install the hypopg package for your PostgreSQL version (e.g. apt install "
                                          "postgresql-17-hypopg), then CREATE EXTENSION hypopg;")))
    track = try_fetch(conn, "SELECT current_setting('pg_stat_statements.track', true) AS t", default=[{"t": None}])[0]["t"]
    items.append(_item("own_queries", "This app's queries kept out of the statistics", "ok" if track == "none" else "warn",
                       "pg_stat_statements doesn't record this role." if track == "none" else
                       "The app filters its own monitoring queries out, but pg_stat_statements still records them. Optional: "
                       "stop recording them at the source (run as a superuser; takes effect on the next connection).",
                       None if track == "none" else _pg_quiet_sql(user)))
    if info["n"] < 160000:
        items.append(_item("generic_plan", "EXPLAIN of normalized queries", "ok",
                           "PostgreSQL < 16: plans are made with a forced generic plan via PREPARE."))
    data = try_fetch(conn, "SELECT pg_has_role(current_user, 'pg_read_all_data', 'USAGE') AS ok", default=None)
    if not info["su"] and not (data and data[0]["ok"]):
        items.append(_item("select", "EXPLAIN application queries", "warn",
                           "EXPLAIN needs SELECT on the tables queries use.",
                           f"GRANT pg_read_all_data TO {user};  -- PostgreSQL 14+, or GRANT SELECT on the application schemas"))
    return items


def _mssql(conn, server):
    from .collectors.sqlserver import setup_sql
    items = []
    v = try_fetch(conn, "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)) AS v, "
                        "CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS e, DB_NAME() AS db", default=[{}])[0]
    items.append(_item("connect", "Connect to the server", "ok", f"SQL Server {v.get('v')} {v.get('e') or ''}".strip()))
    user = server["username"]
    if v.get("db") == "master" and not server.get("database_name"):
        items.append(_item("database", "Application database selected", "warn",
                           "Connected to master: schema, index and missing-index information come from the database you choose.",
                           "Enter the application database name in the Database field."))
    perms = try_fetch(conn, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE') AS srv, "
                            "HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DATABASE STATE') AS dbs, "
                            "HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'SHOWPLAN') AS sp, IS_SRVROLEMEMBER('sysadmin') AS sa",
                      default=[{}])[0]
    items.append(_item("server_state", "Read query and server statistics (VIEW SERVER STATE)", "ok" if perms.get("srv") else "fail",
                       "" if perms.get("srv") else "Needed for query statistics, waits, sessions and counters.",
                       None if perms.get("srv") else f"GRANT VIEW SERVER STATE TO [{user}];"))
    items.append(_item("db_state", "Read database statistics (VIEW DATABASE STATE)", "ok" if perms.get("dbs") else "warn",
                       "" if perms.get("dbs") else "Needed for table sizes, index usage and missing-index suggestions.",
                       None if perms.get("dbs") else f"USE [{v.get('db')}]; GRANT VIEW DATABASE STATE TO [{user}];"))
    items.append(_item("showplan", "Estimated plans (SHOWPLAN, optional)", "ok" if perms.get("sp") else "warn",
                       "" if perms.get("sp") else "Lets index suggestions and plan-change tracking look at estimated plans.",
                       None if perms.get("sp") else f"USE [{v.get('db')}]; GRANT SHOWPLAN TO [{user}];"))
    if perms.get("sa"):
        items.append(_item("least_priv", "Least-privilege monitoring account", "warn",
                           "This login is sysadmin. Use a dedicated monitoring login.", setup_sql()))
    items.append(_item("own_queries", "This app's queries kept out of the statistics", "ok",
                       "Statements reading system views are recognised and left out automatically."))
    return items


def _pg_user_sql(user="dpa_monitor"):
    return (f"CREATE ROLE {user} LOGIN PASSWORD 'choose-a-strong-password';\n"
            f"GRANT pg_monitor TO {user};\n"
            f"GRANT pg_read_all_data TO {user};  -- PostgreSQL 14+, for EXPLAIN\n"
            f"CREATE EXTENSION IF NOT EXISTS pg_stat_statements;\n"
            f"CREATE EXTENSION IF NOT EXISTS hypopg;  -- optional, enables what-if index testing\n"
            f"-- Optional: don't record this app's own statements\n" + _pg_quiet_sql(user))


def _pg_quiet_sql(user):
    return f"ALTER ROLE {user} SET pg_stat_statements.track = 'none';"
