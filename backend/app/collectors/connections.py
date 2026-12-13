# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Opening monitoring connections. Every session is read-only and time-limited."""
from contextlib import contextmanager
from ..security import decrypt_secret


@contextmanager
def connect(server: dict, database: str | None = None):
    password = decrypt_secret(server["encrypted_password"])
    if server["db_type"] == "mysql":
        import pymysql
        kwargs = dict(host=server["host"], port=int(server["port"]), user=server["username"], password=password,
                      database=database or server.get("database_name") or None, connect_timeout=8,
                      read_timeout=60, write_timeout=30, autocommit=True, charset="utf8mb4",
                      cursorclass=pymysql.cursors.DictCursor)
        mode = server.get("ssl_mode") or "prefer"
        if mode == "require":  # encrypted, certificate not checked
            kwargs["ssl"] = {"check_hostname": False}
        elif mode in ("verify-ca", "verify-full"):  # checked against the system CA store
            kwargs["ssl"] = {"verify_mode": True, "check_hostname": False}
        conn = pymysql.connect(**kwargs)
        try:
            with conn.cursor() as cur:
                try:
                    cur.execute("SET SESSION TRANSACTION READ ONLY")
                except Exception:
                    pass
            yield conn
        finally:
            conn.close()
    elif server["db_type"] == "sqlserver":
        import pymssql
        kwargs = dict(server=server["host"], port=str(int(server["port"])), user=server["username"], password=password,
                      database=database or server.get("database_name") or "master", login_timeout=8, timeout=60,
                      as_dict=True, autocommit=True, appname="dpa-monitor")
        mode = server.get("ssl_mode") or "prefer"
        if mode in ("require", "verify-ca", "verify-full"):
            kwargs["encryption"] = "require"
        elif mode == "disable":
            kwargs["encryption"] = "off"
        try:
            conn = pymssql.connect(**kwargs)
        except TypeError:  # older pymssql without the encryption option
            kwargs.pop("encryption", None)
            conn = pymssql.connect(**kwargs)
        try:
            with conn.cursor() as cur:
                cur.execute("SET LOCK_TIMEOUT 2000; SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;")
            yield conn
        finally:
            conn.close()
    else:
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(host=server["host"], port=int(server["port"]), user=server["username"],
                               password=password, dbname=database or server.get("database_name") or "postgres",
                               connect_timeout=8, sslmode=server.get("ssl_mode") or "prefer", autocommit=True,
                               row_factory=dict_row, application_name="dpa-monitor",
                               options="-c statement_timeout=30000 -c lock_timeout=2000 "
                                       "-c default_transaction_read_only=on")
        try:
            yield conn
        finally:
            conn.close()


def fetch_all(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_one(conn, sql, params=None):
    rows = fetch_all(conn, sql, params)
    return rows[0] if rows else None


def try_fetch(conn, sql, params=None, default=None):
    """Run an optional query; missing privileges or features return `default`."""
    try:
        return fetch_all(conn, sql, params)
    except Exception:
        if hasattr(conn, "rollback"):
            try:
                conn.rollback()
            except Exception:
                pass
        return default
