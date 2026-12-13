# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""CREATE / DROP INDEX statements. The app only generates SQL; it never runs it."""
import hashlib
import re

_PG_BARE = re.compile(r"^[a-z_][a-z0-9_$]*$")
_PG_RESERVED = {"all", "analyse", "analyze", "and", "any", "array", "as", "asc", "both", "case", "cast", "check", "collate",
                "column", "constraint", "create", "default", "desc", "distinct", "do", "else", "end", "except", "false",
                "for", "foreign", "from", "grant", "group", "having", "in", "into", "is", "leading", "limit", "not", "null",
                "offset", "on", "only", "or", "order", "primary", "references", "select", "table", "then", "to", "true",
                "union", "unique", "user", "using", "when", "where", "with", "window", "order", "key", "type"}


def q(engine, name):
    if engine == "mysql":
        return "`" + name.replace("`", "``") + "`"
    if engine == "sqlserver":
        return "[" + name.replace("]", "]]") + "]"
    if _PG_BARE.match(name) and name not in _PG_RESERVED:
        return name
    return '"' + name.replace('"', '""') + '"'


def index_name(table, columns, limit):
    base = "ix_" + table + "_" + "_".join(c for c in columns)
    base = re.sub(r"[^A-Za-z0-9_]", "_", base).lower()
    if len(base) <= limit:
        return base
    digest = hashlib.md5(base.encode()).hexdigest()[:6]
    return base[: limit - 7] + "_" + digest


def create_index(engine, schema, table, key, include=(), name=None):
    """key: list of (column, desc)."""
    cols = [c for c, _ in key]
    if engine == "mysql":
        all_cols = list(key) + [(c, False) for c in include if c not in cols]
        name = name or index_name(table, [c for c, _ in all_cols], 64)
        parts = ", ".join(q(engine, c) + (" DESC" if d else "") for c, d in all_cols)
        return (f"CREATE INDEX {q(engine, name)} ON {q(engine, schema)}.{q(engine, table)} ({parts}) "
                f"ALGORITHM=INPLACE, LOCK=NONE;", f"DROP INDEX {q(engine, name)} ON {q(engine, schema)}.{q(engine, table)};", name)
    name = name or index_name(table, cols, 63 if engine != "sqlserver" else 128)
    parts = ", ".join(q(engine, c) + (" DESC" if d else "") for c, d in key)
    inc = [c for c in include if c not in cols]
    inc_sql = f" INCLUDE ({', '.join(q(engine, c) for c in inc)})" if inc else ""
    if engine == "sqlserver":
        t = f"{q(engine, schema)}.{q(engine, table)}"
        return (f"CREATE NONCLUSTERED INDEX {q(engine, name)} ON {t} ({parts}){inc_sql}\n"
                f"  WITH (ONLINE = ON, SORT_IN_TEMPDB = ON);  -- ONLINE needs Enterprise/Azure; remove it on Standard",
                f"DROP INDEX {q(engine, name)} ON {t};", name)
    return (f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {q(engine, name)} ON {q(engine, schema)}.{q(engine, table)} ({parts}){inc_sql};",
            f"DROP INDEX CONCURRENTLY IF EXISTS {q(engine, schema)}.{q(engine, name)};", name)


def hypothetical(schema, table, key, include=()):
    """Statement for hypopg_create_index (no name, no CONCURRENTLY)."""
    cols = [c for c, _ in key]
    parts = ", ".join(q("postgresql", c) + (" DESC" if d else "") for c, d in key)
    inc = [c for c in include if c not in cols]
    inc_sql = f" INCLUDE ({', '.join(q('postgresql', c) for c in inc)})" if inc else ""
    return f"CREATE INDEX ON {q('postgresql', schema)}.{q('postgresql', table)} ({parts}){inc_sql}"


def drop_index(engine, schema, table, index):
    """Returns (test_sql, drop_sql, rollback_sql) for removing an existing index."""
    if engine == "mysql":
        t = f"{q(engine, schema)}.{q(engine, table)}"
        cols = ", ".join(_mysql_col(c) for c in index["columns"])
        unique = "UNIQUE " if index.get("unique") else ""
        return (f"ALTER TABLE {t} ALTER INDEX {q(engine, index['name'])} INVISIBLE;",
                f"DROP INDEX {q(engine, index['name'])} ON {t} ALGORITHM=INPLACE, LOCK=NONE;",
                f"CREATE {unique}INDEX {q(engine, index['name'])} ON {t} ({cols});")
    if engine == "sqlserver":
        t = f"{q(engine, schema)}.{q(engine, table)}"
        cols = ", ".join(q(engine, c) for c in index["columns"])
        inc = f" INCLUDE ({', '.join(q(engine, c) for c in index.get('include') or [])})" if index.get("include") else ""
        unique = "UNIQUE " if index.get("unique") else ""
        return (f"ALTER INDEX {q(engine, index['name'])} ON {t} DISABLE;  -- test first; ALTER INDEX ... REBUILD re-enables it",
                f"DROP INDEX {q(engine, index['name'])} ON {t};",
                f"CREATE {unique}NONCLUSTERED INDEX {q(engine, index['name'])} ON {t} ({cols}){inc};")
    return (None,
            f"DROP INDEX CONCURRENTLY IF EXISTS {q(engine, schema)}.{q(engine, index['name'])};",
            (index.get("definition") or "").replace("CREATE INDEX", "CREATE INDEX CONCURRENTLY", 1) + ";")


def _mysql_col(c):
    m = re.match(r"^(.*)\((\d+)\)$", c)
    if m and not c.startswith("("):
        return f"`{m.group(1)}`({m.group(2)})"
    return c if c.startswith("(") else f"`{c}`"
