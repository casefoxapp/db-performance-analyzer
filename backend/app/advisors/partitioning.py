# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Partitioning and archiving advice for large, growing tables with a date column. Partitioning
by month helps when queries filter on that date range (old months are skipped) and makes
removing old data a quick DROP PARTITION instead of a huge DELETE. Generated SQL only."""
import re
from datetime import date, timedelta
from ..storage import db, iso, utcnow
from .ddl import q as quote

MIN_ROWS = 2_000_000
MIN_BYTES = 2 * 1024 ** 3
DATE_TYPES = {"date", "datetime", "timestamp", "timestamptz", "datetime2", "smalldatetime", "datetimeoffset"}
NAME_HINTS = ("created_at", "created", "createdon", "created_on", "inserted_at", "event_time", "event_date", "logged_at",
              "log_date", "occurred_at", "timestamp", "ts", "date", "order_date", "transaction_date", "updated_at")


def _months(n_back=3, n_fwd=3):
    today = date.today().replace(day=1)
    out = []
    for k in range(-n_back, n_fwd + 1):
        y, m = divmod(today.month - 1 + k, 12)
        start = date(today.year + y, m + 1, 1)
        y2, m2 = divmod(start.month, 12)
        out.append((start, date(start.year + y2, m2 + 1, 1)))
    return out


def _cutoff(months=12):
    d = date.today().replace(day=1)
    y, m = divmod(d.month - 1 - months, 12)
    return date(d.year + y, m + 1, 1)


def _growth(server_id):
    since = iso(utcnow() - timedelta(days=30))
    with db() as c:
        rows = c.execute("SELECT schema_name, table_name, MIN(collected_at) AS t0, MAX(collected_at) AS t1 FROM table_sizes "
                         "WHERE server_id=? AND collected_at>=? GROUP BY schema_name, table_name", (server_id, since)).fetchall()
        out = {}
        for r in rows:
            if r["t0"] == r["t1"]:
                continue
            a = c.execute("SELECT rows FROM table_sizes WHERE server_id=? AND schema_name=? AND table_name=? AND collected_at=?",
                          (server_id, r["schema_name"], r["table_name"], r["t0"])).fetchone()
            b = c.execute("SELECT rows FROM table_sizes WHERE server_id=? AND schema_name=? AND table_name=? AND collected_at=?",
                          (server_id, r["schema_name"], r["table_name"], r["t1"])).fetchone()
            from datetime import datetime
            days = (datetime.fromisoformat(r["t1"]) - datetime.fromisoformat(r["t0"])).total_seconds() / 86400
            if a and b and days > 0.5 and a["rows"] is not None and b["rows"] is not None:
                out[(r["schema_name"], r["table_name"])] = (b["rows"] - a["rows"]) / days
    return out


def _range_use(server_id, table, cols):
    """How much of the workload filters each date column of the table by a range."""
    with db() as c:
        rows = c.execute("SELECT query_text, total_ms FROM query_stats WHERE server_id=? AND query_text LIKE ?",
                         (server_id, f"%{table}%")).fetchall()
    use = {c: [0, 0.0] for c in cols}
    for r in rows:
        text = r["query_text"] or ""
        if not re.search(rf"\b{re.escape(table)}\b", text, re.I):
            continue
        for col in cols:
            if re.search(rf"\b{re.escape(col)}\b[`\"\]]?\s*(>=|<=|>|<|between\b)", text, re.I) or \
                    re.search(rf"(>=|<=|>|<)\s*[`\"\[]?\w*[`\"\]]?\.?[`\"\[]?{re.escape(col)}\b", text, re.I):
                use[col][0] += 1
                use[col][1] += r["total_ms"] or 0
    return use


def _pk(t):
    pk = next((i for i in t.get("indexes", []) if i.get("primary")), None)
    return pk["columns"] if pk else []


def advise(server, schema):
    engine = server["db_type"]
    if not schema:
        return {"items": [], "note": "No schema snapshot yet."}
    growth = _growth(server["id"])
    items = []
    for t in schema.get("tables", []):
        if t.get("engine") in ("partitioned", "matview") or t.get("partitioned"):
            continue
        size = (t.get("data_bytes") or 0) + (t.get("index_bytes") or 0)
        if (t.get("rows") or 0) < MIN_ROWS and size < MIN_BYTES:
            continue
        dcols = [c["name"] for c in t.get("columns", []) if str(c.get("base_type") or "").lower() in DATE_TYPES]
        if not dcols:
            continue
        use = _range_use(server["id"], t["name"], dcols)
        best = max(dcols, key=lambda c: (use[c][1], use[c][0], c.lower() in NAME_HINTS))
        used = use[best][0] > 0
        if not used:
            named = [c for c in dcols if c.lower() in NAME_HINTS]
            if not named:
                continue
            best = named[0]
        col = next(c for c in t["columns"] if c["name"] == best)
        per_day = growth.get((t["schema"], t["name"]))
        kind = "partition" if used else "archive"
        item = {"schema": t["schema"], "table": t["name"], "rows": t.get("rows"), "size_bytes": size, "rows_per_day": per_day,
                "column": best, "column_type": col.get("type"), "kind": kind,
                "queries_filtering": use[best][0], "filtering_ms": use[best][1],
                "reason": (f"{use[best][0]} query pattern(s) filter {t['name']} by a range of {best}; monthly partitions let them skip old months, "
                           f"and old data can be removed by dropping a partition." if used else
                           f"{t['name']} is large and has {best}, but no collected query filters on it. Moving old rows to an archive "
                           f"table keeps the working set small."),
                "warnings": [], "partition_sql": None, "archive_sql": _archive_sql(engine, t, best)}
        if kind == "partition":
            item["partition_sql"], item["warnings"] = _partition_sql(engine, t, col)
        items.append(item)
    items.sort(key=lambda i: (i["kind"] != "partition", -(i["filtering_ms"] or 0), -(i["size_bytes"] or 0)))
    return {"items": items[:25], "min_rows": MIN_ROWS, "min_bytes": MIN_BYTES}


def _partition_sql(engine, t, col):
    s, n, c = t["schema"], t["name"], col["name"]
    pk = _pk(t)
    warns = []
    months = _months()
    if engine == "mysql":
        T, C = f"{quote('mysql', s)}.{quote('mysql', n)}", quote("mysql", c)
        lines = []
        if pk and c not in pk:
            lines.append(f"-- MySQL requires every PRIMARY KEY and UNIQUE key to include {c}:")
            lines.append(f"ALTER TABLE {T} DROP PRIMARY KEY, ADD PRIMARY KEY ({', '.join(quote('mysql', x) for x in pk)}, {C});")
            warns.append(f"The primary key ({', '.join(pk)}) must be extended with {c}; unique keys too.")
        warns.append("Partitioned InnoDB tables can't have foreign keys (in either direction).")
        is_ts = str(col.get("base_type")).lower() == "timestamp"  # TIMESTAMP needs RANGE on UNIX_TIMESTAMP()
        bound = (lambda d: f"UNIX_TIMESTAMP('{d:%Y-%m-%d} 00:00:00')") if is_ts else (lambda d: f"'{d:%Y-%m-%d}'")
        lines.append(f"ALTER TABLE {T} PARTITION BY RANGE (UNIX_TIMESTAMP({C})) (" if is_ts
                     else f"ALTER TABLE {T} PARTITION BY RANGE COLUMNS({C}) (")
        lines.append(f"  PARTITION p_old VALUES LESS THAN ({bound(months[0][0])}),")
        lines += [f"  PARTITION p{a:%Y_%m} VALUES LESS THAN ({bound(b)})," for a, b in months]
        lines.append("  PARTITION p_future VALUES LESS THAN (MAXVALUE)\n);")
        lines.append("-- Each month: ALTER TABLE ... REORGANIZE PARTITION p_future INTO (a new month, p_future);")
        lines.append(f"-- Remove a whole old month instantly: ALTER TABLE {T} DROP PARTITION p_old;")
        warns.append("ALTER TABLE rebuilds the whole table: on a large table use pt-online-schema-change or gh-ost.")
        return "\n".join(lines), warns
    if engine == "postgresql":
        T = f"{quote('postgresql', s)}.{quote('postgresql', n)}"
        new = f"{quote('postgresql', s)}.{quote('postgresql', n + '_partitioned')}"
        C = quote("postgresql", c)
        lines = ["-- PostgreSQL can't partition an existing table in place: create a partitioned copy, move rows, swap names.",
                 f"CREATE TABLE {new} (LIKE {T} INCLUDING DEFAULTS INCLUDING CONSTRAINTS INCLUDING GENERATED) PARTITION BY RANGE ({C});"]
        if pk:
            cols = pk + ([c] if c not in pk else [])
            lines.append(f"ALTER TABLE {new} ADD PRIMARY KEY ({', '.join(quote('postgresql', x) for x in cols)});")
            if c not in pk:
                warns.append(f"Primary and unique keys must include {c}.")
        lines.append(f"CREATE TABLE {quote('postgresql', s)}.{quote('postgresql', n + '_old')} PARTITION OF {new} "
                     f"FOR VALUES FROM (MINVALUE) TO ('{months[0][0]:%Y-%m-%d}');")
        for a, b in months:
            lines.append(f"CREATE TABLE {quote('postgresql', s)}.{quote('postgresql', f'{n}_{a:%Y_%m}')} PARTITION OF {new} "
                         f"FOR VALUES FROM ('{a:%Y-%m-%d}') TO ('{b:%Y-%m-%d}');")
        lines.append(f"CREATE TABLE {quote('postgresql', s)}.{quote('postgresql', n + '_default')} PARTITION OF {new} DEFAULT;")
        lines.append("-- Recreate the other indexes on the new table (they are created on every partition), copy rows in batches,")
        lines.append(f"-- then swap in one short transaction:\n-- BEGIN; ALTER TABLE {T} RENAME TO {quote('postgresql', n + '_unpartitioned')}; "
                     f"ALTER TABLE {new} RENAME TO {quote('postgresql', n)}; COMMIT;")
        lines.append("-- The pg_partman extension can create next month's partition automatically.")
        warns.append("Foreign keys that reference this table need PostgreSQL 12+ and must include the partition key.")
        return "\n".join(lines), warns
    # SQL Server
    T = f"[{s}].[{n}]"
    lines = [f"CREATE PARTITION FUNCTION pf_{n}_month (datetime2) AS RANGE RIGHT FOR VALUES (" +
             ", ".join(f"'{a:%Y-%m-%d}'" for a, _ in months) + ");",
             f"CREATE PARTITION SCHEME ps_{n}_month AS PARTITION pf_{n}_month ALL TO ([PRIMARY]);",
             f"-- Rebuild the clustered index on the scheme (the key must include [{c}]):",
             f"-- CREATE CLUSTERED INDEX ... ON {T} (...) WITH (DROP_EXISTING = ON, ONLINE = ON) ON ps_{n}_month([{c}]);",
             f"-- Remove an old month instantly: ALTER TABLE {T} SWITCH PARTITION 1 TO an empty archive table, or TRUNCATE ... WITH (PARTITIONS (1));"]
    warns.append("ONLINE index rebuilds need Enterprise edition (or Azure SQL).")
    return "\n".join(lines), warns


def _archive_sql(engine, t, c):
    s, n = t["schema"], t["name"]
    pk = _pk(t)
    cut = _cutoff(12)
    if engine == "mysql":
        T, A, C = (f"{quote('mysql', s)}.{quote('mysql', n)}", f"{quote('mysql', s)}.{quote('mysql', n + '_archive')}",
                   quote("mysql", c))
        if len(pk) != 1:
            return (f"CREATE TABLE IF NOT EXISTS {A} LIKE {T};\n-- No single-column primary key: archive with a tool such as "
                    f"pt-archiver --source D={s},t={n} --dest t={n}_archive --where \"{c} < '{cut}'\" --limit 1000 --commit-each")
        P = quote("mysql", pk[0])
        return (f"CREATE TABLE IF NOT EXISTS {A} LIKE {T};\n"
                f"-- Repeat until it moves 0 rows (small batches keep locks short); runs well from a nightly job:\n"
                f"CREATE TEMPORARY TABLE dpa_batch AS SELECT {P} FROM {T} WHERE {C} < '{cut}' ORDER BY {P} LIMIT 5000;\n"
                f"INSERT INTO {A} SELECT t.* FROM {T} t JOIN dpa_batch b USING ({P});\n"
                f"DELETE t FROM {T} t JOIN dpa_batch b USING ({P});\n"
                f"DROP TEMPORARY TABLE dpa_batch;")
    if engine == "postgresql":
        T, A, C = (f"{quote('postgresql', s)}.{quote('postgresql', n)}", f"{quote('postgresql', s)}.{quote('postgresql', n + '_archive')}",
                   quote("postgresql", c))
        key = quote("postgresql", pk[0]) if len(pk) == 1 else "ctid"
        return (f"CREATE TABLE IF NOT EXISTS {A} (LIKE {T} INCLUDING ALL);\n"
                f"-- Repeat until it moves 0 rows:\n"
                f"WITH moved AS (\n  DELETE FROM {T} WHERE {key} IN (SELECT {key} FROM {T} WHERE {C} < '{cut}' LIMIT 5000)\n"
                f"  RETURNING *)\nINSERT INTO {A} SELECT * FROM moved;\n-- Afterwards: VACUUM (ANALYZE) {T};")
    T, A = f"[{s}].[{n}]", f"[{s}].[{n}_archive]"
    return (f"-- Create {A} with the same columns first, then repeat until 0 rows:\n"
            f"DELETE TOP (5000) FROM {T} OUTPUT DELETED.* INTO {A} WHERE [{c}] < '{cut}';")
