# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Lookup helpers over a schema inventory (the dict collect_schema returns)."""


class Catalog:
    def __init__(self, data: dict, engine: str):
        self.engine = engine
        self.data = data or {"tables": []}
        self.tables: dict[tuple[str, str], dict] = {}
        self.by_name: dict[str, list[dict]] = {}
        for t in self.data.get("tables", []):
            t["_cols"] = {c["name"].lower(): c for c in t.get("columns", [])}
            self.tables[(t["schema"].lower(), t["name"].lower())] = t
            self.by_name.setdefault(t["name"].lower(), []).append(t)

    def resolve(self, name: str, db: str | None = None, default_schema: str | None = None):
        n = (name or "").lower()
        if db:
            return self.tables.get((db.lower(), n))
        if default_schema:
            t = self.tables.get((default_schema.lower(), n))
            if t:
                return t
        if self.engine in ("postgresql", "sqlserver"):
            t = self.tables.get(("public" if self.engine == "postgresql" else "dbo", n))
            if t:
                return t
        candidates = self.by_name.get(n, [])
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    def column(table: dict, name: str):
        return table["_cols"].get((name or "").lower())

    @staticmethod
    def ndv(table: dict, name: str):
        c = table["_cols"].get((name or "").lower())
        return c.get("ndv") if c else None

    @staticmethod
    def key(table: dict):
        return f"{table['schema']}.{table['name']}"
