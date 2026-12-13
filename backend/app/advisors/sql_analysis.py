# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Parses SQL (normalized digests or real statements) and records, per table, which columns are
used for equality, ranges, joins, sorting, grouping and output. This is the raw material for
index candidates, much like SQL Server's missing-index equality / inequality / include columns."""
import hashlib
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from .catalog import Catalog

DIALECT = {"mysql": "mysql", "postgresql": "postgres", "sqlserver": "tsql"}

_MYSQL_IN_ELLIPSIS = re.compile(r"\(\s*\.\.\.\s*\)")
_MYSQL_Q_ELLIPSIS = re.compile(r"\?\s*(?:,\s*\?\s*)*,\s*\.\.\.")
_PG_SQUASHED = re.compile(r"/\*\s*,\s*\.\.\.\s*\*/")
_LEADING = re.compile(r"^\s*(?:/\*.*?\*/\s*|--[^\n]*\n\s*)*\(?\s*(\w+)", re.S)

VALUE_TYPES = (exp.Literal, exp.Placeholder, exp.Parameter, exp.Null, exp.Boolean)


def statement_kind(sql: str) -> str:
    m = _LEADING.match(sql or "")
    word = m.group(1).lower() if m else ""
    return {"select": "select", "with": "select", "insert": "insert", "replace": "insert", "update": "update",
            "delete": "delete"}.get(word, "other")


def prepare_sql(text: str, engine: str):
    """Make digest text parseable. Returns (sql, problem)."""
    if not text or not text.strip():
        return None, "empty"
    s = text.strip()
    if engine == "mysql":
        if s.endswith("...") and not s.endswith("(...)"):
            return None, "truncated"
        s = _MYSQL_IN_ELLIPSIS.sub("(?)", s)
        s = _MYSQL_Q_ELLIPSIS.sub("?", s)
    else:
        s = _PG_SQUASHED.sub("", s)
    s = s.strip().rstrip(";").strip()
    if ";" in re.sub(r"'(?:[^']|'')*'", "", s):
        return None, "multiple statements"
    return s, None


def normalize(text: str, engine: str) -> str:
    """Replace literals with placeholders so repeated statements from a log group together."""
    try:
        tree = sqlglot.parse_one(text, read=DIALECT[engine])
        tree = tree.transform(lambda n: exp.Placeholder() if isinstance(n, exp.Literal) else n)
        return tree.sql(dialect=DIALECT[engine])
    except Exception:
        s = re.sub(r"'(?:[^']|'')*'", "?", text)
        s = re.sub(r"\b\d+(?:\.\d+)?\b", "?", s)
        return re.sub(r"\s+", " ", s).strip()


def fingerprint(text: str) -> str:
    return hashlib.md5(re.sub(r"\s+", " ", text.lower()).strip().encode()).hexdigest()


@dataclass
class TableUsage:
    schema: str
    table: str
    alias: str
    eq: list = field(default_factory=list)        # equality / IN / IS NULL columns, in order seen
    eq_kind: dict = field(default_factory=dict)    # column -> {"eq","in","null","join"}
    range: list = field(default_factory=list)
    order: list = field(default_factory=list)      # [(column, desc)]
    group: list = field(default_factory=list)
    columns: set = field(default_factory=set)      # every column of this table the query touches
    star: bool = False
    is_write: bool = False

    @property
    def key(self):
        return f"{self.schema}.{self.table}"

    def describe(self):
        parts = []
        filters = [c for c in self.eq if self.eq_kind.get(c, set()) - {"join"}]
        joins = [c for c in self.eq if "join" in self.eq_kind.get(c, set())]
        if filters:
            parts.append("filters on " + ", ".join(filters))
        if joins:
            parts.append("joins on " + ", ".join(joins))
        if self.range:
            parts.append("range on " + ", ".join(self.range))
        if self.order:
            parts.append("sorts by " + ", ".join(c + (" DESC" if d else "") for c, d in self.order))
        if self.group:
            parts.append("groups by " + ", ".join(self.group))
        return "; ".join(parts) or "reads table"


@dataclass
class QueryAnalysis:
    kind: str
    ok: bool = False
    error: str | None = None
    usages: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    write_table: str | None = None
    has_limit: bool = False
    is_plain_select: bool = False
    tree: object = field(default=None, repr=False)  # parsed statement, for the rewrite advisor
    engine: str = "mysql"


def _arg(node, *names):
    for n in names:
        v = node.args.get(n)
        if v is not None:
            return v
    return None


def _unparen(e):
    while isinstance(e, exp.Paren):
        e = e.this
    return e


def _flatten(e, cls):
    e = _unparen(e)
    if isinstance(e, cls):
        return _flatten(e.left, cls) + _flatten(e.right, cls)
    return [e] if e is not None else []


class _Source:
    def __init__(self, kind, table=None):
        self.kind, self.table = kind, table  # kind: table | derived | unknown


class _Scope:
    """One SELECT (or the top of an UPDATE/DELETE) and the tables in its FROM clause."""

    def __init__(self, owner, catalog: Catalog, default_schema, ctes, analysis: QueryAnalysis):
        self.owner, self.catalog, self.default_schema, self.ctes, self.qa = owner, catalog, default_schema, ctes, analysis
        self.sources: dict[str, _Source] = {}
        self.uses: dict[str, TableUsage] = {}

    def add_source(self, node):
        if node is None:
            return
        alias = (node.alias_or_name or "").lower()
        if isinstance(node, exp.Table) and node.name and not isinstance(node.this, exp.Func):
            if not node.db and node.name.lower() in self.ctes:
                self.sources[alias] = _Source("derived")
                return
            t = self.catalog.resolve(node.name, node.db or None, self.default_schema)
            if t is None:
                self.sources[alias] = _Source("unknown")
            else:
                self.sources[alias] = _Source("table", t)
                self.uses[alias] = TableUsage(t["schema"], t["name"], alias)
        elif alias:
            self.sources[alias] = _Source("derived")

    def owns(self, node):
        return node.find_ancestor(exp.Select, exp.Update, exp.Delete) is self.owner

    def resolve(self, col: exp.Column):
        """Returns (alias, actual column name), 'outer' for a reference to an enclosing query,
        or None when it can't be pinned to one table."""
        name = col.name
        if not name or isinstance(col.this, exp.Star):
            return None
        q = (col.table or "").lower()
        if q:
            src = self.sources.get(q)
            if src is None:
                return "outer"
            if src.kind != "table":
                return None
            c = Catalog.column(src.table, name)
            return (q, c["name"]) if c else None
        hits = [(a, Catalog.column(s.table, name)) for a, s in self.sources.items() if s.kind == "table"]
        hits = [(a, c) for a, c in hits if c]
        if len(hits) == 1:
            return hits[0][0], hits[0][1]["name"]
        if not hits and self.sources and all(s.kind == "table" for s in self.sources.values()):
            return "outer"
        return None

    def local(self, e):
        e = _unparen(e)
        if isinstance(e, exp.Column) and self.owns(e):
            r = self.resolve(e)
            return r if isinstance(r, tuple) else None
        return None

    def is_value(self, e):
        e = _unparen(e)
        if isinstance(e, VALUE_TYPES) or isinstance(e, (exp.Subquery, exp.Select)):
            return True
        for col in e.find_all(exp.Column):
            if self.owns(col) and isinstance(self.resolve(col), tuple):
                return False
        return True

    def has_local_column(self, e):
        return any(self.owns(c) and isinstance(self.resolve(c), tuple) for c in e.find_all(exp.Column))

    def add(self, ref, kind):
        alias, col = ref
        u = self.uses.get(alias)
        if u is None:
            return
        if kind == "range":
            if col not in u.range:
                u.range.append(col)
            return
        if col not in u.eq:
            u.eq.append(col)
        u.eq_kind.setdefault(col, set()).add(kind)

    def note(self, kind, ref_or_expr, message, **extra):
        table = column = None
        if isinstance(ref_or_expr, tuple):
            u = self.uses.get(ref_or_expr[0])
            table = u.key if u else None
            column = ref_or_expr[1]
        self.qa.notes.append({"type": kind, "table": table, "column": column, "message": message, **extra})

    def classify(self, cond):
        cond = _unparen(cond)
        if cond is None:
            return
        if isinstance(cond, exp.Or):
            branches = [_unparen(b) for b in _flatten(cond, exp.Or)]
            refs = set()
            for b in branches:
                if isinstance(b, exp.EQ):
                    r = self.local(b.left) if self.is_value(b.right) else (self.local(b.right) if self.is_value(b.left) else None)
                elif isinstance(b, exp.In):
                    r = self.local(b.this)
                else:
                    r = None
                refs.add(r)
            if len(refs) == 1 and None not in refs:
                self.add(refs.pop(), "in")
            elif any(self.has_local_column(b) for b in branches):
                self.note("or_condition", None, "OR across different columns: one index can't serve every branch. "
                                                 "Separate indexes per branch or a UNION ALL rewrite may help.")
            return
        if isinstance(cond, (exp.EQ, exp.NullSafeEQ)):
            lc, rc = self.local(cond.left), self.local(cond.right)
            if lc and rc:
                if lc[0] != rc[0]:
                    self.add(lc, "join")
                    self.add(rc, "join")
            elif lc and self.is_value(cond.right):
                self.add(lc, "eq")
            elif rc and self.is_value(cond.left):
                self.add(rc, "eq")
            else:
                self.non_sargable(cond.left, cond.right)
            return
        if isinstance(cond, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            lc, rc = self.local(cond.left), self.local(cond.right)
            if lc and not rc and self.is_value(cond.right):
                self.add(lc, "range")
            elif rc and not lc and self.is_value(cond.left):
                self.add(rc, "range")
            elif not (lc and rc):
                self.non_sargable(cond.left, cond.right)
            return
        if isinstance(cond, exp.Between):
            lc = self.local(cond.this)
            if lc and self.is_value(cond.args.get("low")) and self.is_value(cond.args.get("high")):
                self.add(lc, "range")
            return
        if isinstance(cond, exp.In):
            lc = self.local(cond.this)
            if lc and (cond.args.get("query") is not None or all(self.is_value(x) for x in cond.expressions)):
                self.add(lc, "in")
            return
        if isinstance(cond, exp.Is):
            lc = self.local(cond.this)
            if lc and isinstance(cond.expression, exp.Null):
                self.add(lc, "null")
            return
        if isinstance(cond, exp.ILike):
            lc = self.local(cond.this)
            if lc:
                self.note("ilike", lc, f"ILIKE on {lc[1]} can't use a plain b-tree index. A pg_trgm GIN index or an "
                                       f"index on lower({lc[1]}) with a matching rewrite can.")
            return
        if isinstance(cond, exp.Like):
            lc = self.local(cond.this)
            pat = _unparen(cond.expression)
            if not lc:
                return
            if isinstance(pat, exp.Literal) and pat.is_string:
                if pat.this.startswith(("%", "_")):
                    self.note("leading_wildcard", lc, f"LIKE '{pat.this[:30]}' on {lc[1]} starts with a wildcard, so no "
                                                      f"b-tree index can help. Consider full-text search or trigram indexes.")
                else:
                    self.add(lc, "range")
            elif self.is_value(pat):
                self.add(lc, "range")
            return
        if isinstance(cond, exp.Column):
            lc = self.local(cond)
            if lc:
                self.add(lc, "eq")

    def non_sargable(self, left, right):
        for side, other in ((left, right), (right, left)):
            side_u = _unparen(side)
            if not isinstance(side_u, exp.Column) and self.has_local_column(side_u) and self.is_value(other):
                cols = [self.resolve(c) for c in side_u.find_all(exp.Column) if self.owns(c)]
                cols = [c for c in cols if isinstance(c, tuple)]
                if cols:
                    dialect = DIALECT.get(self.catalog.engine, "mysql")
                    bare = side_u.transform(lambda n: exp.column(n.name) if isinstance(n, exp.Column) else n)
                    self.note("non_sargable", cols[0], f"Expression {side_u.sql(dialect=dialect)[:80]} wraps column {cols[0][1]}, "
                                                       f"so a normal index on it can't be used. Rewrite the condition to compare "
                                                       f"the bare column, or add an expression (functional) index.",
                              expression=bare.sql(dialect=dialect), func=type(side_u).__name__.lower(),
                              columns=sorted({c[1] for c in cols}))
                return


def analyze(text: str, engine: str, catalog: Catalog, default_schema: str | None = None) -> QueryAnalysis:
    qa = QueryAnalysis(kind=statement_kind(text or ""))
    sql, problem = prepare_sql(text, engine)
    if problem:
        qa.error = problem
        return qa
    if qa.kind == "other":
        qa.error = "not a SELECT/INSERT/UPDATE/DELETE"
        return qa
    try:
        tree = sqlglot.parse_one(sql, read=DIALECT[engine])
    except Exception as e:
        qa.error = "parse error"
        return qa
    if tree is None:
        qa.error = "parse error"
        return qa
    qa.ok = True
    qa.tree, qa.engine = tree, engine
    qa.is_plain_select = isinstance(tree, (exp.Select, exp.Union)) or (
        hasattr(exp, "SetOperation") and isinstance(tree, getattr(exp, "SetOperation")))
    ctes = {(c.alias_or_name or "").lower() for c in tree.find_all(exp.CTE)}

    owners = []
    if isinstance(tree, (exp.Update, exp.Delete)):
        owners.append(tree)
    if isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
        target = tree.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table):
            t = catalog.resolve(target.name, target.db or None, default_schema)
            if t:
                qa.write_table = Catalog.key(t)
    owners.extend(tree.find_all(exp.Select))

    for owner in owners:
        scope = _Scope(owner, catalog, default_schema, ctes, qa)
        joins = owner.args.get("joins") or []
        if isinstance(owner, exp.Select):
            frm = _arg(owner, "from", "from_")
            if frm is not None:
                scope.add_source(frm.this)
                for extra in frm.expressions or []:
                    scope.add_source(extra)
        else:
            target = owner.this
            if isinstance(target, exp.Schema):
                target = target.this
            scope.add_source(target)
            frm = _arg(owner, "from", "from_")
            if frm is not None:
                scope.add_source(frm.this)
            for t in owner.args.get("using") or []:
                scope.add_source(t)
        for j in joins:
            scope.add_source(j.this)
        if not scope.uses:
            continue

        where = owner.args.get("where")
        conds = _flatten(where.this, exp.And) if where is not None else []
        for j in joins:
            on = j.args.get("on")
            if on is not None:
                conds += _flatten(on, exp.And)
            using = j.args.get("using") or []
            if using:
                for ident in using:
                    name = ident.name
                    for alias, src in scope.sources.items():
                        if src.kind == "table":
                            c = Catalog.column(src.table, name)
                            if c:
                                scope.add((alias, c["name"]), "join")
        for cond in conds:
            scope.classify(cond)

        if isinstance(owner, exp.Select):
            table_aliases = [a for a, s in scope.sources.items() if s.kind == "table"]
            single = len(scope.sources) == 1 and len(table_aliases) == 1
            if owner.args.get("limit") is not None:
                qa.has_limit = True
            order = owner.args.get("order")
            if order is not None and single:
                items = []
                for o in order.expressions:
                    r = scope.local(o.this)
                    if not r:
                        items = []
                        break
                    items.append((r[1], bool(o.args.get("desc"))))
                scope.uses[table_aliases[0]].order = items
            group = owner.args.get("group")
            if group is not None and single:
                items = []
                for g in group.expressions:
                    r = scope.local(g)
                    if not r:
                        items = []
                        break
                    items.append(r[1])
                scope.uses[table_aliases[0]].group = items
            for p in owner.expressions:
                if isinstance(p, exp.Star):
                    for u in scope.uses.values():
                        u.star = True
                elif isinstance(p, exp.Column) and isinstance(p.this, exp.Star):
                    u = scope.uses.get((p.table or "").lower())
                    if u:
                        u.star = True
            for col in owner.find_all(exp.Column):
                if scope.owns(col):
                    r = scope.resolve(col)
                    if isinstance(r, tuple) and r[0] in scope.uses:
                        scope.uses[r[0]].columns.add(r[1])
        else:
            for u in scope.uses.values():
                u.star = True  # covering columns don't apply to UPDATE/DELETE
                u.is_write = True
        qa.usages.extend(scope.uses.values())
    return qa
