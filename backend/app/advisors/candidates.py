# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Index candidates from analysed queries.

For each query and table: equality columns first (most selective first), then one range
column or the ORDER BY / GROUP BY columns, then the other columns the query reads as
INCLUDE (PostgreSQL) or trailing key columns (MySQL) so the index can cover the query.
Candidates an existing index already serves are dropped; candidates one wider candidate
can serve are merged into it. Each candidate is weighted by the time its queries spend."""
import math
import re
from .catalog import Catalog
from . import ddl

MAX_KEY = 5
MAX_INCLUDE = 5
MIN_ROWS = 1000

BAD_KEY_TYPES = {
    "mysql": {"tinytext", "text", "mediumtext", "longtext", "tinyblob", "blob", "mediumblob", "longblob", "json",
              "geometry", "point", "linestring", "polygon"},
    "postgresql": {"json", "xml", "tsvector", "point", "polygon", "line", "circle", "box", "path"},
}


def _plain(col):
    return re.sub(r"\(\d+\)$", "", col).lower()


def benefit_factor(q):
    """How likely a better index is to help this query, from the server's own signals."""
    if q.get("no_index_used") or q.get("no_good_index_used"):
        return 1.0
    ex, ret, calls = q.get("rows_examined"), q.get("rows_returned"), q.get("calls") or 0
    if ex is not None and calls:
        per_row = ex / max(ret or 0, calls)
        if per_row >= 100:
            return 1.0
        if per_row >= 10:
            return 0.7
        return 0.2
    return 0.6


def table_factor(rows):
    if rows < MIN_ROWS:
        return 0.0
    if rows < 10_000:
        return 0.4
    if rows < 100_000:
        return 0.8
    return 1.0


def _key_ok(engine, table, col):
    c = Catalog.column(table, col)
    if not c:
        return False
    base = (c.get("base_type") or "").lower()
    if engine == "postgresql" and base.startswith("_"):
        return False
    return base not in BAD_KEY_TYPES[engine]


def _ndv(table, col):
    return Catalog.ndv(table, col) or 0


def served_by(index, eq, tail):
    """True when an existing index already supports this access path: its leading columns are
    the equality columns (any order) followed by the same range / sort columns."""
    if index.get("partial") or index.get("expression") or index.get("valid") is False or index.get("visible") is False:
        return False
    if (index.get("method") or "btree") not in ("btree",):
        return False
    cols = [_plain(c) for c in index["columns"]]
    n = len(eq)
    if len(cols) < n + len(tail):
        return False
    if set(cols[:n]) != {c.lower() for c in eq}:
        return False
    return all(cols[n + i] == c.lower() for i, (c, _) in enumerate(tail))


def extendable(index, eq, tail):
    """An existing non-unique index that is a strict prefix of the candidate: widening it is
    better than adding a second, overlapping index."""
    if index.get("unique") or index.get("primary") or index.get("constraint") or index.get("partial") or index.get("expression"):
        return False
    cols = [_plain(c) for c in index["columns"]]
    key = [c.lower() for c in eq] + [c.lower() for c, _ in tail]
    if not cols or len(cols) >= len(key):
        return False
    n = min(len(cols), len(eq))
    if set(cols[:n]) - {c.lower() for c in eq}:
        return False
    return all(cols[i] == key[i] for i in range(len(eq), len(cols)))


class Candidate:
    def __init__(self, table, eq, tail, include):
        self.table = table
        self.eq, self.tail, self.include = list(eq), list(tail), set(include)
        self.prefix_sets = [frozenset(c.lower() for c in eq)] if eq else []
        self.queries = {}  # qkey -> {"weight":, "how":}
        self.weight = 0.0

    @property
    def key(self):
        return [(c, False) for c in self.eq] + list(self.tail)

    def add_query(self, qkey, weight, how):
        prev = self.queries.get(qkey)
        if prev is None or prev["weight"] < weight:
            self.weight += weight - (prev["weight"] if prev else 0)
            self.queries[qkey] = {"weight": weight, "how": how}

    def absorb(self, other):
        for k, v in other.queries.items():
            self.add_query(k, v["weight"], v["how"])
        # Covering columns help only when ALL of a query's columns fit: add the other query's
        # columns only if every one of them fits, never a partial set that covers nothing.
        key = {c.lower() for c in self.eq} | {t.lower() for t, _ in self.tail}
        extra = {c for c in other.include if c not in self.include and c.lower() not in key}
        if len(self.include) + len(extra) <= MAX_INCLUDE:
            self.include.update(extra)
        self.prefix_sets.extend(other.prefix_sets)

    def can_absorb(self, other):
        """Can this candidate's index serve `other` too?"""
        if other.tail:
            return {c.lower() for c in other.eq} == {c.lower() for c in self.eq} and \
                [c.lower() for c, _ in self.tail[:len(other.tail)]] == [c.lower() for c, _ in other.tail] and \
                all(d == od for (_, d), (_, od) in zip(self.tail, other.tail))
        o = frozenset(c.lower() for c in other.eq)
        mine = {c.lower() for c in self.eq}
        if not o or not o <= mine:
            return False
        # every prefix the merged index must offer has to nest inside the others
        sets = self.prefix_sets + [o]
        return all(a <= b or b <= a for a in sets for b in sets)

    def ordered_eq(self):
        """Order equality columns so every absorbed candidate's columns form a prefix; within
        each step put the most selective column first."""
        sets = sorted(set(self.prefix_sets), key=len)
        out = []
        for s in sets:
            rest = [c for c in self.eq if c.lower() in s and c not in out]
            out += sorted(rest, key=lambda c: (-_ndv(self.table, c), c))
        out += sorted([c for c in self.eq if c not in out], key=lambda c: (-_ndv(self.table, c), c))
        return out


def candidates_for_usage(engine, usage, table, has_limit):
    """0-2 candidates for one table in one query: the filter access path, and (for joins) the
    lookup path when this table is the inner side."""
    kinds = usage.eq_kind
    filters = [c for c in usage.eq if kinds.get(c, set()) - {"join"} and _key_ok(engine, table, c)]
    joins = [c for c in usage.eq if kinds.get(c) == {"join"} and _key_ok(engine, table, c)]
    ranges = [c for c in usage.range if c not in usage.eq and _key_ok(engine, table, c)]
    order = [(c, d) for c, d in usage.order if _key_ok(engine, table, c)] if len(usage.order) else []
    if len(order) != len(usage.order):
        order = []
    group = [c for c in usage.group if _key_ok(engine, table, c)] if usage.group else []

    # An existing unique index fully pinned by equality: the access is already a single-row lookup.
    eq_all = {c.lower() for c in filters + joins}
    for idx in table.get("indexes", []):
        if idx.get("unique") and not idx.get("partial") and not idx.get("expression"):
            if {_plain(c) for c in idx["columns"]} <= eq_all:
                return []

    out = []
    for eq in ([filters] + ([filters + joins] if joins else [])):
        if len(eq) > MAX_KEY:
            eq = sorted(eq, key=lambda c: -_ndv(table, c))[:MAX_KEY]
        tail = []
        if order and not ranges:
            tail = [(c, d) for c, d in order if c not in eq]
        elif ranges:
            tail = [(sorted(ranges, key=lambda c: -_ndv(table, c))[0], False)]
        elif group:
            tail = [(c, False) for c in group if c not in eq]
        tail = tail[:max(MAX_KEY - len(eq), 0)]
        if not eq and not tail:
            continue
        if not eq and tail and not (ranges or (order and has_limit)):
            continue  # an index only for GROUP BY / ORDER BY without LIMIT rarely pays off
        # Skip low-selectivity equality-only candidates (e.g. a status column with 3 values).
        known = [_ndv(table, c) for c in eq]
        if eq and not tail and all(known) and math.prod(known) < 5:
            continue  # matches more than ~20% of the table: a scan is usually as good
        include = set()
        if not usage.star and not usage.is_write:
            key_cols = {c.lower() for c in eq} | {c.lower() for c, _ in tail}
            rest = sorted(c for c in usage.columns if c.lower() not in key_cols)
            if engine == "mysql":  # InnoDB secondary indexes already carry the primary key
                pk = next((i for i in table.get("indexes", []) if i.get("primary")), None)
                pk_cols = {_plain(c) for c in pk["columns"]} if pk else set()
                rest = [c for c in rest if c.lower() not in pk_cols]
            if 0 < len(rest) <= MAX_INCLUDE and all(_key_ok(engine, table, c) for c in rest):
                include = set(rest)
        out.append(Candidate(table, eq, tail, include))
    return out


def build(engine, workload, analyses, catalog, total_weight):
    """workload: list of query dicts; analyses: qkey -> QueryAnalysis. Returns (recommendations, stats)."""
    pool: dict[str, list[Candidate]] = {}
    for q in workload:
        qa = analyses.get(q["qkey"])
        if not qa or not qa.ok:
            continue
        bf = benefit_factor(q)
        for u in qa.usages:
            table = catalog.tables.get((u.schema.lower(), u.table.lower()))
            if not table:
                continue
            tf = table_factor(table.get("rows") or 0)
            if tf == 0:
                continue
            for cand in candidates_for_usage(engine, u, table, qa.has_limit):
                if any(served_by(i, cand.eq, cand.tail) for i in table.get("indexes", [])):
                    continue
                cand.add_query(q["qkey"], q["weight_ms"] * bf * tf, u.describe())
                pool.setdefault(Catalog.key(table), []).append(cand)

    recs = []
    for tkey, cands in pool.items():
        cands.sort(key=lambda c: (-(len(c.eq) + len(c.tail)), -c.weight))
        chosen: list[Candidate] = []
        for c in cands:
            target = next((x for x in chosen if x.can_absorb(c)), None)
            if target:
                target.absorb(c)
            else:
                chosen.append(c)
        chosen.sort(key=lambda c: -c.weight)
        for c in chosen[:4]:
            if c.weight <= 0:
                continue
            recs.append(_to_rec(engine, c, total_weight))
    recs.sort(key=lambda r: -r["weight_ms"])
    return recs[:30]


def _to_rec(engine, c: Candidate, total_weight):
    t = c.table
    eq = c.ordered_eq()
    replaces = next((i for i in t.get("indexes", []) if extendable(i, eq, c.tail)), None)
    if replaces:
        # The wider index must start with the old one's columns so it still serves its queries.
        lead = [e for col in replaces["columns"] for e in eq if e.lower() == _plain(col)]
        reordered = lead + [e for e in eq if e not in lead]
        if all({x.lower() for x in reordered[:len(s)]} == s for s in c.prefix_sets):
            eq = reordered
        else:
            replaces = None
    key = [(col, False) for col in eq] + list(c.tail)
    include = sorted(c.include)
    include = [col for col in include if col.lower() not in {k.lower() for k, _ in key}]
    if engine == "mysql" and len(key) + len(include) > MAX_KEY + 1:
        include = []  # trailing columns that can't cover the query only make the index wider
    create_sql, rollback_sql, name = ddl.create_index(engine, t["schema"], t["name"], key, include)
    share = 100.0 * c.weight / total_weight if total_weight else 0.0
    impact = "high" if share >= 10 else "medium" if share >= 2 else "low"
    reasons = []
    eq_desc = ", ".join(eq)
    if eq:
        reasons.append(f"Equality / join columns first: {eq_desc}.")
    if c.tail:
        reasons.append("Then " + ", ".join(col + (" DESC" if d else "") for col, d in c.tail) +
                       " to serve the range condition or return rows already sorted.")
    if include:
        reasons.append(("INCLUDE " if engine == "postgresql" else "Trailing columns ") + ", ".join(include) +
                       " so the query can be answered from the index alone.")
    if replaces:
        reasons.append(f"Existing index {replaces['name']} ({', '.join(replaces['columns'])}) is a prefix of this one: "
                       f"create this index, confirm plans use it, then drop {replaces['name']}.")
    warnings = []
    idx_count = len(t.get("indexes", []))
    if idx_count >= 8:
        warnings.append(f"{t['name']} already has {idx_count} indexes; each one slows inserts and updates.")
    writes = (t.get("stats") or {}).get("writes")
    if writes and t.get("rows") and writes > 5 * t["rows"]:
        warnings.append(f"{t['name']} is write-heavy; measure insert/update latency after adding the index.")
    if engine == "postgresql" and t.get("engine") == "partitioned":
        warnings.append("Partitioned table: CREATE INDEX CONCURRENTLY is not supported on the parent. Create it on each "
                        "partition concurrently, then CREATE INDEX ON ONLY the parent and ATTACH PARTITION each one.")
    return {
        "type": "replace" if replaces else "create",
        "source": "heuristic",
        "schema": t["schema"], "table": t["name"], "name": name,
        "columns": [col for col, _ in key], "desc_columns": [col for col, d in key if d], "include": include,
        "ddl": create_sql, "rollback_ddl": rollback_sql,
        "replaces_index": replaces["name"] if replaces else None,
        "weight_ms": c.weight, "workload_share_pct": round(share, 2), "impact": impact,
        "query_keys": sorted(c.queries, key=lambda k: -c.queries[k]["weight"]),
        "query_how": {k: v["how"] for k, v in c.queries.items()},
        "table_rows": t.get("rows"), "table_indexes": idx_count,
        "reasons": reasons, "warnings": warnings,
        "_eq": eq, "_tail": c.tail, "_engine": engine,
    }
