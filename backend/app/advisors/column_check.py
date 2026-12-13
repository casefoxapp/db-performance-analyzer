# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Evidence check for index suggestions: every column must come from the queries it is meant to help.

A key column must be used by at least one supporting query on that table to filter, join, compare
a range, sort or group. A covering (INCLUDE / trailing) column must be read by a supporting query.
Columns are also checked for order: a column only ever compared as a range stops the index seek,
so nothing a query filters on by equality may come after it. Suggestions from the rules engine
should always pass; AI suggestions are trimmed or discarded when they don't."""


def roles(qa, schema, table):
    """How one analysed query uses the columns of one table (all its references merged)."""
    out = {"filter": set(), "join": set(), "range": set(), "order": set(), "group": set(), "read": set(),
           "star": False, "write": False}
    if not qa or not qa.ok:
        return None
    found = False
    for u in qa.usages:
        if u.schema.lower() != schema.lower() or u.table.lower() != table.lower():
            continue
        found = True
        for c in u.eq:
            kinds = u.eq_kind.get(c, set())
            if kinds - {"join"}:
                out["filter"].add(c.lower())
            if "join" in kinds:
                out["join"].add(c.lower())
        out["range"].update(c.lower() for c in u.range)
        out["order"].update(c.lower() for c, _ in u.order)
        out["group"].update(c.lower() for c in u.group)
        out["read"].update(c.lower() for c in u.columns)
        out["star"] = out["star"] or u.star
        out["write"] = out["write"] or u.is_write
    return out if found else None


def brief(qa):
    """Per-table column roles for the AI prompt (column names only, never values)."""
    if not qa or not qa.ok:
        return []
    seen, out = set(), []
    for u in qa.usages:
        if u.key.lower() in seen:
            continue
        seen.add(u.key.lower())
        r = roles(qa, u.schema, u.table)
        item = {"table": u.key}
        for k, label in (("filter", "filters"), ("join", "joins"), ("range", "ranges"), ("group", "group_by")):
            if r[k]:
                item[label] = sorted(r[k])
        if u.order:
            item["order_by"] = [c + (" DESC" if d else "") for c, d in u.order]
        if r["read"]:
            item["reads"] = sorted(r["read"])
        if r["star"] and not r["write"]:
            item["select_star"] = True
        if r["write"]:
            item["write"] = True
        out.append(item)
    return out


SEEK = ("filter", "join")
KEY_ROLES = ("filter", "join", "range", "order", "group")


def check(schema, table, columns, include, qkeys, analyses):
    """Returns (problems, key_columns_kept, include_kept). problems is a list of plain-language strings."""
    used = [r for r in (roles(analyses.get(k), schema, table) for k in qkeys) if r]
    if not used:
        return [f"none of its supporting queries reads {table}"], [], []
    problems, keep = [], []
    for c in columns:
        lc = c.lower()
        if any(lc in r[role] for r in used for role in KEY_ROLES):
            keep.append(c)
        else:
            read = any(lc in r["read"] for r in used)
            problems.append(f"{c} is not filtered, joined, compared, sorted or grouped by any supporting query"
                            + (" (it is only read)" if read else " (no supporting query uses it)"))
    # A range-only column ends the seek: an equality column after it can't narrow the search.
    for i, c in enumerate(keep):
        lc = c.lower()
        if any(lc in r["range"] for r in used) and not any(lc in r[s] for r in used for s in SEEK + ("order", "group")):
            later = [x for x in keep[i + 1:] if any(x.lower() in r[s] for r in used for s in SEEK)]
            if later:
                problems.append(f"{', '.join(later)} must come before the range column {c}")
            break
    inc_keep = []
    key_lower = {c.lower() for c in keep}
    for c in include or []:
        lc = c.lower()
        if lc in key_lower:
            continue
        if any(lc in r["read"] for r in used):
            inc_keep.append(c)
        else:
            problems.append(f"covering column {c} is not read by any supporting query")
    return problems, keep, inc_keep
