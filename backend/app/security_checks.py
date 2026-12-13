# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Security checks of each monitored server's configuration and accounts. Read-only: every
finding comes with the SQL a DBA can review and run; the app never runs it."""
import logging
from datetime import timedelta
from .collectors.connections import try_fetch
from .storage import db, iso, utcnow, get_state, set_state

log = logging.getLogger("dpa.security")
EVERY_HOURS = 24


def _f(key, severity, title, detail, fix=None):
    return {"key": key, "severity": severity, "title": title, "detail": detail, "fix": fix}


def _q(name):
    return "'" + str(name).replace("'", "''") + "'"


# ------------------------------------------------------------------ MySQL

def mysql_checks(conn):
    out = []
    v = {r["Variable_name"]: str(r["Value"]) for r in try_fetch(conn, "SHOW GLOBAL VARIABLES WHERE Variable_name IN "
         "('require_secure_transport','local_infile','secure_file_priv','have_ssl','tls_version','validate_password.policy',"
         "'validate_password_policy','default_password_lifetime','log_bin_trust_function_creators','skip_networking',"
         "'bind_address','version')", default=[])}
    if v.get("require_secure_transport", "OFF").upper() in ("OFF", "0"):
        out.append(_f("mysql.secure_transport", "warning", "Unencrypted connections are allowed",
                      "require_secure_transport is OFF, so clients can connect without TLS and passwords and data can cross the network in clear text.",
                      "SET PERSIST require_secure_transport = ON;  -- check that every application connects with TLS first"))
    if v.get("have_ssl", "YES").upper() == "DISABLED":
        out.append(_f("mysql.no_tls", "critical", "TLS is not available", "have_ssl is DISABLED: no connection can be encrypted.",
                      "Configure ssl_cert / ssl_key / ssl_ca in my.cnf (MySQL 8 creates certificates automatically) and restart."))
    tls = v.get("tls_version", "")
    if {"TLSv1", "TLSv1.1"} & {x.strip() for x in tls.split(",")}:
        out.append(_f("mysql.old_tls", "warning", "Old TLS versions are enabled", f"tls_version = {tls}.",
                      "SET PERSIST tls_version = 'TLSv1.2,TLSv1.3';"))
    if v.get("local_infile", "OFF").upper() in ("ON", "1"):
        out.append(_f("mysql.local_infile", "warning", "LOAD DATA LOCAL is enabled",
                      "local_infile = ON lets a compromised or malicious server read files from client machines, and clients load files into the database.",
                      "SET PERSIST local_infile = OFF;"))
    if "secure_file_priv" in v and v["secure_file_priv"] == "":
        out.append(_f("mysql.secure_file_priv", "warning", "File import/export is not restricted",
                      "secure_file_priv is empty: accounts with the FILE privilege can read and write files anywhere the MySQL process can.",
                      "Set secure_file_priv to a dedicated directory (or NULL) under [mysqld] in my.cnf and restart."))
    if "validate_password.policy" not in v and "validate_password_policy" not in v:
        out.append(_f("mysql.password_policy", "info", "No password strength policy",
                      "The validate_password component is not installed, so weak passwords are accepted.",
                      "INSTALL COMPONENT 'file://component_validate_password';"))
    if v.get("log_bin_trust_function_creators", "OFF").upper() in ("ON", "1"):
        out.append(_f("mysql.trust_function_creators", "info", "Any user with CREATE ROUTINE can create functions",
                      "log_bin_trust_function_creators = ON.", "SET PERSIST log_bin_trust_function_creators = OFF;"))
    users = try_fetch(conn, "SELECT user, host, authentication_string, account_locked, Super_priv, Grant_priv, File_priv, "
                            "Shutdown_priv FROM mysql.user", default=None)
    if users is None:
        out.append(_f("mysql.accounts_unreadable", "info", "Account checks skipped",
                      "The monitoring user can't read mysql.user, so empty passwords, anonymous accounts and remote root "
                      "logins weren't checked. Optional:", "GRANT SELECT ON mysql.user TO 'dpa_monitor'@'%';"))
        return out
    for u in users:
        name, host = u["user"], u["host"]
        acct = f"{_q(name)}@{_q(host)}"
        locked = str(u.get("account_locked") or "N").upper() == "Y"
        if locked or name.startswith("mysql.") or name in ("rdsadmin",):
            continue
        if name == "":
            out.append(_f(f"mysql.anon:{host}", "critical", f"Anonymous account ''@'{host}'",
                          "Anyone can connect without a user name.", f"DROP USER {acct};"))
            continue
        if not u.get("authentication_string"):
            out.append(_f(f"mysql.nopass:{name}@{host}", "critical", f"Account {name}@{host} has no password",
                          "Anyone who can reach the server can log in as this user.",
                          f"ALTER USER {acct} IDENTIFIED BY 'choose-a-strong-password';"))
        if name == "root" and host not in ("localhost", "127.0.0.1", "::1"):
            out.append(_f(f"mysql.remote_root:{host}", "warning", f"root can log in from '{host}'",
                          "The root account accepts remote connections. Use named administrator accounts and keep root local.",
                          f"DROP USER {acct};  -- after creating a named admin account"))
        powerful = [p for p, col in (("SUPER", "Super_priv"), ("GRANT OPTION", "Grant_priv"), ("FILE", "File_priv"),
                                     ("SHUTDOWN", "Shutdown_priv")) if str(u.get(col) or "N").upper() == "Y"]
        if host == "%" and powerful and name != "root":
            out.append(_f(f"mysql.wide_priv:{name}", "warning", f"{name}@'%' has {', '.join(powerful)} from any host",
                          "A powerful account that accepts connections from anywhere. Limit its host or its privileges.",
                          f"REVOKE {', '.join(powerful)} ON *.* FROM {acct};  -- or RENAME USER {acct} TO {_q(name)}@'10.%'"))
    return out


# ------------------------------------------------------------------ PostgreSQL

SAFE_SUPERUSERS = {"postgres", "rdsadmin", "azure_superuser", "cloudsqladmin", "alloydbadmin", "supabase_admin"}


def pg_checks(conn):
    out = []
    s = {r["name"]: r["setting"] for r in try_fetch(conn, "SELECT name, setting FROM pg_settings WHERE name IN "
         "('ssl','password_encryption','log_connections','listen_addresses','server_version_num')", default=[])}
    if s.get("ssl") == "off":
        out.append(_f("pg.ssl", "warning", "TLS is off", "ssl = off: every connection, including passwords, is unencrypted.",
                      "-- install a certificate (server.crt / server.key) first, then:\nALTER SYSTEM SET ssl = on;\nSELECT pg_reload_conf();"))
    if s.get("password_encryption") == "md5":
        out.append(_f("pg.md5", "warning", "Passwords are stored as MD5",
                      "password_encryption = md5. SCRAM-SHA-256 is much harder to crack; existing passwords change when they are next set.",
                      "ALTER SYSTEM SET password_encryption = 'scram-sha-256';\nSELECT pg_reload_conf();\n-- then reset each role's password"))
    supers = [r["rolname"] for r in try_fetch(conn, "SELECT rolname FROM pg_roles WHERE rolsuper AND rolcanlogin", default=[])]
    extra = [r for r in supers if r not in SAFE_SUPERUSERS]
    if extra:
        out.append(_f("pg.superusers", "warning" if len(extra) > 1 else "info", f"{len(extra)} extra superuser login(s)",
                      "Superusers bypass every permission check: " + ", ".join(extra) + ". Give applications ordinary roles.",
                      "\n".join(f"ALTER ROLE {r} NOSUPERUSER;" for r in extra)))
    pub = try_fetch(conn, "SELECT has_schema_privilege('public', 'public', 'CREATE') AS ok", default=None)
    if pub and pub[0]["ok"]:
        out.append(_f("pg.public_create", "warning", "Everyone can create objects in the public schema",
                      "PUBLIC has CREATE on schema public (the default before PostgreSQL 15), which allows search_path tricks.",
                      "REVOKE CREATE ON SCHEMA public FROM PUBLIC;"))
    hba = try_fetch(conn, "SELECT line_number, type, database, user_name, address, auth_method FROM pg_hba_file_rules "
                          "WHERE error IS NULL", default=None)
    if hba is None:
        out.append(_f("pg.hba_unreadable", "info", "pg_hba.conf not checked",
                      "Reading pg_hba_file_rules needs a superuser (or, on PostgreSQL 15+, an explicit grant).",
                      "GRANT SELECT ON pg_hba_file_rules TO dpa_monitor;  -- PostgreSQL 15+\n"
                      "GRANT EXECUTE ON FUNCTION pg_hba_file_rules() TO dpa_monitor;"))
    for r in hba or []:
        if r["type"] == "local":
            continue
        where = f"line {r['line_number']}: {r['type']} {','.join(r['database'] or [])} {','.join(r['user_name'] or [])} {r['address'] or ''}"
        if r["auth_method"] == "trust":
            out.append(_f(f"pg.hba_trust:{r['line_number']}", "critical", "Network logins without a password (trust)",
                          f"pg_hba.conf {where} accepts connections without any password.",
                          f"-- in pg_hba.conf line {r['line_number']}, change 'trust' to 'scram-sha-256', then:\nSELECT pg_reload_conf();"))
        elif r["auth_method"] == "password":
            out.append(_f(f"pg.hba_password:{r['line_number']}", "warning", "Passwords sent in clear text",
                          f"pg_hba.conf {where} uses 'password', which sends the password unencrypted.",
                          f"-- in pg_hba.conf line {r['line_number']}, change 'password' to 'scram-sha-256', then:\nSELECT pg_reload_conf();"))
        elif r["type"] == "host" and r["address"] in ("0.0.0.0", "::") and r["auth_method"] == "md5":
            out.append(_f(f"pg.hba_open:{r['line_number']}", "info", "Logins accepted from any address without TLS",
                          f"pg_hba.conf {where}: 'host' allows unencrypted connections from anywhere.",
                          f"-- change 'host' to 'hostssl' on line {r['line_number']} and use scram-sha-256"))
    return out


# ------------------------------------------------------------------ SQL Server

def mssql_checks(conn):
    out = []
    cfg = {r["name"]: int(r["value"] or 0) for r in try_fetch(conn, "SELECT name, CAST(value_in_use AS int) AS value FROM sys.configurations "
           "WHERE name IN ('xp_cmdshell','Ole Automation Procedures','clr enabled','cross db ownership chaining',"
           "'remote access','Ad Hoc Distributed Queries')", default=[])}
    if cfg.get("xp_cmdshell"):
        out.append(_f("mssql.xp_cmdshell", "critical", "xp_cmdshell is enabled", "SQL logins with access can run operating-system commands.",
                      "EXEC sp_configure 'show advanced options', 1; RECONFIGURE;\nEXEC sp_configure 'xp_cmdshell', 0; RECONFIGURE;"))
    if cfg.get("Ole Automation Procedures"):
        out.append(_f("mssql.ole", "warning", "OLE Automation procedures are enabled", "Allows COM objects to be created from T-SQL.",
                      "EXEC sp_configure 'Ole Automation Procedures', 0; RECONFIGURE;"))
    if cfg.get("Ad Hoc Distributed Queries"):
        out.append(_f("mssql.adhoc", "warning", "Ad hoc distributed queries are enabled", "OPENROWSET/OPENDATASOURCE can reach other servers.",
                      "EXEC sp_configure 'Ad Hoc Distributed Queries', 0; RECONFIGURE;"))
    if cfg.get("cross db ownership chaining"):
        out.append(_f("mssql.chaining", "warning", "Cross-database ownership chaining is on", "Permissions can leak across databases.",
                      "EXEC sp_configure 'cross db ownership chaining', 0; RECONFIGURE;"))
    if cfg.get("clr enabled"):
        out.append(_f("mssql.clr", "info", "CLR is enabled", "Review which assemblies are loaded and their permission sets.",
                      "EXEC sp_configure 'clr enabled', 0; RECONFIGURE;  -- only if no CLR code is used"))
    sa = try_fetch(conn, "SELECT name, is_disabled FROM sys.server_principals WHERE sid = 0x01", default=[])
    if sa and not sa[0]["is_disabled"]:
        out.append(_f("mssql.sa", "warning", f"The built-in administrator login [{sa[0]['name']}] is enabled",
                      "It's the first target of password-guessing attacks. Use named administrator logins.",
                      f"ALTER LOGIN [{sa[0]['name']}] DISABLE;"))
    for r in try_fetch(conn, "SELECT name FROM sys.sql_logins WHERE is_disabled = 0 AND is_policy_checked = 0", default=[]):
        out.append(_f(f"mssql.policy:{r['name']}", "warning", f"Login [{r['name']}] ignores the password policy",
                      "CHECK_POLICY is OFF, so weak passwords and unlimited guessing are allowed.",
                      f"ALTER LOGIN [{r['name']}] WITH CHECK_POLICY = ON;"))
    admins = [r["name"] for r in try_fetch(conn, """
        SELECT m.name FROM sys.server_role_members rm
        JOIN sys.server_principals r ON r.principal_id = rm.role_principal_id
        JOIN sys.server_principals m ON m.principal_id = rm.member_principal_id
        WHERE r.name = 'sysadmin' AND m.is_disabled = 0 AND m.name NOT LIKE 'NT SERVICE\\%' AND m.name NOT LIKE '##%'""", default=[])]
    if len(admins) > 3:
        out.append(_f("mssql.sysadmins", "warning", f"{len(admins)} logins are sysadmin", ", ".join(admins[:20]),
                      "\n".join(f"ALTER SERVER ROLE sysadmin DROP MEMBER [{a}];  -- review first" for a in admins[:20])))
    enc = try_fetch(conn, "SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id = @@SPID", default=[])
    if enc and str(enc[0]["encrypt_option"]).upper() == "FALSE":
        out.append(_f("mssql.encrypt", "info", "This connection is not encrypted",
                      "Consider Force Encryption in SQL Server Configuration Manager.", None))
    return out


# ------------------------------------------------------------------ storing and alerting

def run(server, conn):
    engine = server["db_type"]
    findings = mysql_checks(conn) if engine == "mysql" else pg_checks(conn) if engine == "postgresql" else mssql_checks(conn)
    now = iso()
    new = []
    with db() as c:
        open_rows = {r["fkey"]: r for r in c.execute("SELECT * FROM security_findings WHERE server_id=? AND resolved_at IS NULL",
                                                     (server["id"],))}
        for f in findings:
            if f["key"] in open_rows:
                c.execute("UPDATE security_findings SET severity=?, title=?, detail=?, fix=?, last_seen=? WHERE id=?",
                          (f["severity"], f["title"], f["detail"], f["fix"], now, open_rows[f["key"]]["id"]))
            else:
                c.execute("INSERT INTO security_findings(server_id,fkey,severity,title,detail,fix,first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?)",
                          (server["id"], f["key"], f["severity"], f["title"], f["detail"], f["fix"], now, now))
                new.append(f)
        keys = {f["key"] for f in findings}
        for k, r in open_rows.items():
            if k not in keys:
                c.execute("UPDATE security_findings SET resolved_at=? WHERE id=?", (now, r["id"]))
    set_state(server["id"], "security_checked_at", now)
    first_run = not open_rows and get_state(server["id"], "security_alerted") is None
    set_state(server["id"], "security_alerted", True)
    serious = [f for f in new if f["severity"] in ("critical", "warning")]
    if serious:
        from .alerts import emit
        worst = "critical" if any(f["severity"] == "critical" for f in serious) else "warning"
        emit(server["id"], "security", worst, f"{len(serious)} {'' if first_run else 'new '}security finding(s)",
             "\n".join(f"• {f['title']}" for f in serious[:10]), dedupe_key=f"security:{now[:13]}", tab="security")
    return findings


def due(server_id):
    last = get_state(server_id, "security_checked_at")
    return not last or last < iso(utcnow() - timedelta(hours=EVERY_HOURS))


def list_findings(server_id):
    with db() as c:
        open_ = [dict(r) for r in c.execute("SELECT * FROM security_findings WHERE server_id=? AND resolved_at IS NULL "
                                            "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, first_seen",
                                            (server_id,))]
        fixed = [dict(r) for r in c.execute("SELECT * FROM security_findings WHERE server_id=? AND resolved_at IS NOT NULL "
                                            "ORDER BY resolved_at DESC LIMIT 30", (server_id,))]
    return {"open": open_, "resolved": fixed, "checked_at": get_state(server_id, "security_checked_at")}
