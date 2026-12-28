"""Random queries whose answer is fully determined, in SQL that several engines share.

Rules that keep one right answer: LIMIT only after sorting by every output column, no window
function that depends on the order of ties, whole numbers only, NULL order always written out,
no aggregate over a column of an outer query."""

from __future__ import annotations

from dataclasses import dataclass, field

from .choices import Choices

TABLES = ("t0", "t1", "t2")
COLUMNS = (("id", "int"), ("a", "int"), ("b", "int"), ("s", "str"))
INTS = ("0", "1", "2", "3", "-1")
STRS = ("'a'", "'b'", "''")
CMP = ("=", "<>", "<", "<=", ">", ">=")

Col = tuple[str, str]  # SQL text, type


@dataclass(frozen=True)
class Table:
    rows: list[tuple]
    keyed: bool = False  # id is declared a primary key
    churn: bool = False  # extra rows were inserted, then deleted


@dataclass(frozen=True)
class Case:
    choices: list[int]
    tables: dict[str, Table]
    sql: str = ""
    spans: list = field(default_factory=list, compare=False, repr=False)

    @property
    def size(self) -> tuple[int, int]:
        cells = sum(1 + len(str(c)) for t in self.tables.values() for r in t.rows for c in r)
        flags = sum(t.keyed + t.churn for t in self.tables.values())
        return len(self.sql) + 2 * cells + 5 * flags, sum(self.choices)


class Writer:
    def __init__(self, ch: Choices):
        self.ch = ch
        self.n = 0
        self.ctes: list[tuple[str, list[str]]] = []
        self.sub: list[tuple[str, list[str]]] = []  # derived tables, kept so they can repeat

    def name(self, prefix: str = "x") -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    # values

    def value(self, kind: str, cols: list[Col], outer: list[Col], depth: int) -> str:
        ch = self.ch
        with ch.span("value"):
            mine = [c for c, k in cols if k == kind]
            how = ch.pick(9 if depth > 0 else 7)
            if how <= 3 and mine:
                return ch.of(mine)
            if how == 4 and kind == "int" and mine:
                return f"({ch.of(mine)} {ch.of(('+', '-', '*'))} {ch.of(INTS)})"
            if how == 5 and mine:
                return f"COALESCE({ch.of(mine)}, {self.const(kind)})"
            if how == 6 and depth > 0:
                p = self.pred(cols, outer, depth - 1)
                x, y = (self.value(kind, cols, outer, 0) for _ in range(2))
                return f"CASE WHEN {p} THEN {x} ELSE {y} END"
            if how >= 7:
                return self.scalar(kind, cols + outer, depth - 1)
            return self.const(kind)

    def const(self, kind: str) -> str:
        return self.ch.of(INTS if kind == "int" else STRS)

    def scalar(self, kind: str, outer: list[Col], depth: int) -> str:
        """A subquery that always gives exactly one value."""
        src, cols = self.source(depth)
        mine = [c for c, k in cols if k == kind]
        agg = self.aggregate(kind, cols) if kind == "int" or mine else "MAX('a')"
        return f"(SELECT {agg} FROM {src}{self.where(cols, outer, depth, often=True)})"

    def aggregate(self, kind: str, cols: list[Col]) -> str:
        # Never mentions outer columns: SQL moves such an aggregate to the outer query, and not
        # every engine follows, so the query would have two readings.
        ch = self.ch
        nums = [c for c, k in cols if k == "int"]
        if kind == "str":
            strs = [c for c, k in cols if k == "str"]
            body = f"{ch.of(('MIN', 'MAX'))}({ch.of(strs) if strs else self.const('str')})"
        else:
            fn = ch.of(("COUNT(*)", "COUNT", "SUM", "MIN", "MAX", "COUNT(DISTINCT", "SUM(DISTINCT"))
            if fn == "COUNT(*)" or not nums:
                body = "COUNT(*)"
            else:
                arg = ch.of(nums)
                body = f"{fn} {arg})" if "(" in fn else f"{fn}({arg})"
        if ch.chance(6):
            body += f" FILTER (WHERE {self.pred(cols, [], 0)})"
        return body

    # conditions

    def pred(self, cols: list[Col], outer: list[Col], depth: int) -> str:
        ch = self.ch
        with ch.span("pred"):
            how = ch.pick(13 if depth > 0 else 7)
            kind = ch.of(("int", "int", "str"))
            both = cols + outer
            if how <= 2:
                a = self.value(kind, cols, outer, 0)
                return f"{a} {ch.of(CMP)} {self.value(kind, both, [], 0)}"
            if how == 3:
                return f"{self.value(kind, cols, outer, 0)} IS {ch.of(('', 'NOT '))}NULL"
            if how == 4:
                items = [self.const(kind) for _ in range(1 + ch.pick(3))]
                items += ["NULL"] * ch.chance(4)
                no = ch.of(("", "NOT "))
                return f"{self.value(kind, cols, outer, 0)} {no}IN ({', '.join(items)})"
            if how == 5:
                a, b, c = (self.value("int", both, [], 0) for _ in range(3))
                return f"{a} BETWEEN {b} AND {c}"
            if how == 6:
                a, b = (self.value(kind, both, [], 0) for _ in range(2))
                return f"{a} IS {ch.of(('', 'NOT '))}DISTINCT FROM {b}"
            if how in (7, 8):
                a, b = (self.pred(cols, outer, depth - 1) for _ in range(2))
                return f"({a} {ch.of(('AND', 'OR'))} {b})"
            if how == 9:
                return f"NOT ({self.pred(cols, outer, depth - 1)})"
            if how == 10:
                src, inner = self.source(depth - 1)
                w = self.where(inner, both, depth - 1, often=True)
                return f"{ch.of(('', 'NOT '))}EXISTS (SELECT 1 FROM {src}{w})"
            if how == 11:
                src, inner = self.source(depth - 1)
                w = self.where(inner, both, depth - 1)
                x = self.value(kind, inner, [], 0)
                no = ch.of(("", "NOT "))
                return f"{self.value(kind, cols, outer, 0)} {no}IN (SELECT {x} FROM {src}{w})"
            a = self.value(kind, cols, outer, 0)
            return f"{a} {ch.of(CMP)} {self.scalar(kind, both, depth - 1)}"

    def where(self, cols, outer, depth, often: bool = False) -> str:
        if self.ch.pick(6) >= (2 if often else 4):
            return f" WHERE {self.pred(cols, outer, depth)}"
        return ""

    # FROM

    def leaf(self, depth: int) -> tuple[str, list[Col]]:
        ch = self.ch
        with ch.span("leaf"):
            alias = self.name()
            how = ch.pick(8)
            if how >= 6 and self.sub:
                sql, kinds = ch.of(self.sub)
            elif how >= 4 and depth > 0:
                sql, kinds = self.query(depth - 1)
                sql = f"({sql})"
                self.sub.append((sql, kinds))
            elif how == 3 and self.ctes:
                sql, kinds = ch.of(self.ctes)
            else:
                return f"{ch.of(TABLES)} {alias}", [(f"{alias}.{c}", k) for c, k in COLUMNS]
            return f"{sql} {alias}", [(f"{alias}.c{i}", k) for i, k in enumerate(kinds)]

    def source(self, depth: int) -> tuple[str, list[Col]]:
        ch = self.ch
        with ch.span("source"):
            sql, cols = self.leaf(depth)
            for _ in range((0, 0, 1, 1, 2)[ch.pick(5)]):
                if depth > 0 and ch.chance(12):
                    more_sql, more = self.newer_join(cols, depth)
                    sql, cols = sql + more_sql, cols + more
                    continue
                right, more = self.leaf(depth)
                kind = ch.of(("JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN", "CROSS JOIN"))
                sql += f" {kind} {right}"
                if kind != "CROSS JOIN":
                    ours = [c for c, k in cols if k == "int"]
                    theirs = [c for c, k in more if k == "int"]
                    if ours and theirs and ch.pick(5):
                        on = f"{ch.of(ours)} = {ch.of(theirs)}"
                        if ch.chance(4):
                            on += f" AND {self.pred(cols + more, [], 0)}"
                    else:
                        on = self.pred(cols + more, [], 0)
                    sql += f" ON {on}"
                cols = cols + more
            return sql, cols

    def newer_join(self, cols: list[Col], depth: int) -> tuple[str, list[Col]]:
        """Joins that SQLite lacks. The others still check each other."""
        ch = self.ch
        x = self.name()
        nums = [c for c, k in cols if k == "int"]
        if nums and ch.pick(2):
            # id is unique, so at most one row is nearest.
            on = f"{ch.of(nums)} {ch.of(('>=', '>', '<=', '<'))} {x}.id"
            if ch.pick(2):
                on += f" AND {ch.of(nums)} = {x}.{ch.of(('a', 'b'))}"
            sql = f" ASOF {ch.of(('', 'LEFT '))}JOIN {ch.of(TABLES)} {x} ON {on}"
            return sql, [(f"{x}.{c}", k) for c, k in COLUMNS]
        src, inner = self.source(depth - 1)
        out = [self.value("int", inner, cols, 0), self.aggregate("int", inner)]
        body = out[1] if ch.pick(2) else out[0]
        where = self.where(inner, cols, depth - 1, often=True)
        kind = ch.of(("CROSS JOIN", "LEFT JOIN"))
        on = " ON TRUE" if kind == "LEFT JOIN" else ""
        sql = f" {kind} LATERAL (SELECT {body} AS c0 FROM {src}{where}) {x}{on}"
        return sql, [(f"{x}.c0", "int")]

    # SELECT

    def select(self, kinds: list[str], depth: int) -> str:
        ch = self.ch
        with ch.span("select"):
            how = ch.pick(6)
            src, cols = self.source(depth)
            where = self.where(cols, [], depth)
            if how in (2, 3):
                return self.grouped(kinds, src, cols, where, depth)
            if how == 4:
                return self.windowed(kinds, src, cols, where, depth)
            out = [self.value(k, cols, [], depth) for k in kinds]
            distinct = "DISTINCT " if how == 5 else ""
            return f"SELECT {distinct}{self.named(out)} FROM {src}{where}"

    @staticmethod
    def named(out: list[str]) -> str:
        return ", ".join(f"{e} AS c{i}" for i, e in enumerate(out))

    def grouped(self, kinds, src, cols, where, depth) -> str:
        ch = self.ch
        keys: list[str] = []
        out = []
        for k in kinds:
            mine = [c for c, kk in cols if kk == k]
            if mine and ch.pick(2):
                key = ch.of(mine)
                keys.append(key)
                out.append(key)
            else:
                out.append(self.aggregate(k, cols))
        keys = list(dict.fromkeys(keys))
        sql = f"SELECT {self.named(out)} FROM {src}{where}"
        if keys:
            style = ch.pick(6)
            body = ", ".join(keys)
            if style == 4:
                body = f"{ch.of(('ROLLUP', 'CUBE'))} ({body})"
            elif style == 5:
                body = f"GROUPING SETS (({body}), ({keys[0]}), ())"
            sql += f" GROUP BY {body}"
            if ch.chance(4):
                having = self.aggregate("int", cols)
                sql += f" HAVING {having} {ch.of(CMP)} {self.const('int')}"
        return sql

    def windowed(self, kinds, src, cols, where, depth) -> str:
        ch = self.ch
        nums = [c for c, k in cols if k == "int"]
        out = []
        for k in kinds:
            if k != "int" or not nums or not ch.pick(3):
                out.append(self.value(k, cols, [], 0))
                continue
            part = f"PARTITION BY {ch.of(cols)[0]} " if ch.pick(2) else ""
            order = (
                f"ORDER BY {ch.of(nums)} {ch.of(('ASC', 'DESC'))} NULLS {ch.of(('FIRST', 'LAST'))}"
            )
            fn = ch.of(("COUNT(*)", "RANK()", "DENSE_RANK()", "SUM", "MIN", "MAX", "COUNT"))
            frame = ""
            if "(" not in fn:
                fn = f"{fn}({ch.of(nums)})"
                if ch.chance(3):
                    lo = ch.of(("UNBOUNDED PRECEDING", "1 PRECEDING", "CURRENT ROW"))
                    hi = ch.of(("CURRENT ROW", "1 FOLLOWING", "UNBOUNDED FOLLOWING"))
                    frame = f" {ch.of(('RANGE', 'GROUPS'))} BETWEEN {lo} AND {hi}"
                elif ch.chance(3):
                    order = ""
            out.append(f"{fn} OVER ({(part + order).strip()}{frame})")
        last = ""
        if nums and ch.chance(8):
            by = f"ORDER BY {ch.of(nums)} ASC NULLS LAST"
            last = f" QUALIFY RANK() OVER ({by}) <= {1 + ch.pick(2)}"
        return f"SELECT {self.named(out)} FROM {src}{where}{last}"

    def query(self, depth: int) -> tuple[str, list[str]]:
        ch = self.ch
        with ch.span("query"):
            kinds = [ch.of(("int", "int", "int", "str")) for _ in range(1 + ch.pick(3))]
            sql = self.select(kinds, depth)
            if ch.chance(5):
                op = ch.of(("UNION ALL", "UNION", "INTERSECT", "EXCEPT"))
                # The same arm twice is the pattern that plan sharing looks for.
                arm = sql if ch.chance(4) else self.select(kinds, depth)
                sql = f"SELECT * FROM ({sql}) u1 {op} SELECT * FROM ({arm}) u2"
            if ch.chance(4):
                by = ", ".join(
                    f"{i + 1} {ch.of(('ASC', 'DESC'))} NULLS {ch.of(('FIRST', 'LAST'))}"
                    for i in range(len(kinds))
                )
                sql = f"SELECT * FROM ({sql}) u3 ORDER BY {by} LIMIT {1 + ch.pick(4)}"
                if ch.chance(3):
                    sql += f" OFFSET {1 + ch.pick(2)}"
            return sql, kinds


def write(choices: list[int] | None = None, seed: int | None = None) -> tuple[str, Choices]:
    ch = Choices(choices, seed)
    w = Writer(ch)
    head = ""
    if ch.chance(4):
        body, kinds = w.query(1)
        w.ctes.append(("w0", kinds))
        head = f"WITH w0 AS ({body}) "
    sql, _ = w.query(2)
    return head + sql, ch


def rows(ch: Choices, n: int) -> list[tuple]:
    out = []
    for i in range(n):
        a, b = (ch.of((0, 1, 2, 3, None)) for _ in range(2))
        out.append((i + 1, a, b, ch.of(("a", "b", "", None))))
    return out


def make(seed: int) -> Case:
    sql, ch = write(seed=seed)
    data = Choices(seed=seed + 1_000_000_007)
    tables = {
        t: Table(rows(data, data.pick(9)), keyed=data.chance(3), churn=data.chance(5))
        for t in TABLES
    }
    return Case(ch.made, tables, sql, ch.spans)
