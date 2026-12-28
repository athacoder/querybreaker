"""Decide which engine is wrong, name the optimizer rule behind it, and cut the case down."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from .choices import shorter, shrink
from .engines import Duck, Fusion, Lite, Result
from .generate import Case, Table, write
from .trim import parse, pieces_removed, render

WORDS = (
    "LEFT JOIN", "RIGHT JOIN", "FULL JOIN", "CROSS JOIN", "NOT EXISTS", "EXISTS", "NOT IN (SELECT",
    "IN (SELECT", "NOT IN", "UNION ALL", "UNION", "INTERSECT", "EXCEPT", "GROUPING SETS", "ROLLUP",
    "CUBE", "GROUP BY", "HAVING", "OVER", "DISTINCT FROM", "COUNT(DISTINCT", "SUM(DISTINCT",
    "SELECT DISTINCT", "FILTER", "LIMIT", "OFFSET", "WITH", "CASE", "COALESCE", "BETWEEN", "JOIN",
)  # fmt: skip


OPTIMIZED = "its optimizer changes the answer"
PLAIN = "it is wrong only with the optimizer off"
EITHER = "its optimizer changes the answer, and nobody else can say which is right"


@dataclass(frozen=True)
class Verdict:
    engine: str  # the engine that is wrong
    kind: str  # "wrong rows" or "internal error"
    how: str  # what shows it

    @property
    def itself(self) -> bool:
        """DuckDB disagrees with itself, so switching its rules off one by one can explain it."""
        return self.how in (OPTIMIZED, PLAIN, EITHER)


class Bench:
    """The engines, loaded once and reused for every case."""

    def __init__(self, fusion: bool = True):
        self.duck, self.lite = Duck(), Lite()
        self.fusion = Fusion() if fusion else None
        self.versions = {"duckdb": self.duck.version, "sqlite": self.lite.version}
        if self.fusion:
            self.versions["datafusion"] = self.fusion.version

    def results(self, case: Case) -> dict[str, Result]:
        self.duck.load(case.tables)
        self.lite.load(case.tables)
        out = {
            "duckdb": self.duck.run(case.sql),
            "duckdb without optimizer": self.duck.run(case.sql, optimizer=False),
            "sqlite": self.lite.run(case.sql),
        }
        if self.fusion:
            self.fusion.load(case.tables)
            out["datafusion"] = self.fusion.run(case.sql)
        return out

    def culprits(self, case: Case) -> list[str]:
        """Rules that, switched off alone, bring back the answer given without the optimizer."""
        self.duck.load(case.tables)
        right = self.duck.run(case.sql, optimizer=False)
        return [r for r in self.duck.rules() if self.duck.run(case.sql, without=r) == right]


def broke(r: Result) -> bool:
    """The engine tripped over itself, as opposed to refusing the query."""
    return isinstance(r, str) and ("INTERNAL Error" in r or "FatalException" in r)


def judge(got: dict[str, Result]) -> Verdict | None:
    on, off = got["duckdb"], got["duckdb without optimizer"]
    if broke(on) or broke(off):
        return Verdict("duckdb", "internal error", "an internal check failed")
    if isinstance(on, list) and isinstance(off, list) and on != off:
        others = [got[k] for k in ("sqlite", "datafusion") if isinstance(got.get(k), list)]
        if others and all(r == off for r in others):
            return Verdict("duckdb", "wrong rows", OPTIMIZED)
        if others and all(r == on for r in others):
            return Verdict("duckdb", "wrong rows", PLAIN)
        return Verdict("duckdb", "wrong rows", EITHER)
    rows = {k: v for k, v in got.items() if isinstance(v, list) and k != "duckdb without optimizer"}
    if len(rows) < 2:
        return None
    for name, r in rows.items():
        rest = [v for k, v in rows.items() if k != name]
        if len(rest) > 1 and r != rest[0] and all(v == rest[0] for v in rest):
            return Verdict(name, "wrong rows", "every other engine agrees on another answer")
    if set(rows) == {"duckdb", "datafusion"} and rows["duckdb"] != rows["datafusion"]:
        return Verdict("unsettled", "wrong rows", "two engines differ and no third could run it")
    return None


def simpler(case: Case) -> Iterator[Case]:
    for name, t in case.tables.items():

        def swap(new: Table, name=name) -> Case:
            return replace(case, tables=case.tables | {name: new})

        if t.rows:
            yield swap(Table([]))
        for flag in ("keyed", "churn"):
            if getattr(t, flag):
                yield swap(replace(t, **{flag: False}))
        for i in range(len(t.rows)):
            yield swap(replace(t, rows=t.rows[:i] + t.rows[i + 1 :]))
    if case.choices:
        for choices in shorter(case.choices, case.spans):
            sql, ch = write(choices)
            yield replace(case, choices=ch.made, sql=sql, spans=ch.spans)
    else:
        for sql in pieces_removed(case.sql):
            yield replace(case, sql=sql)
    for name, t in case.tables.items():
        taken = {r[0] for r in t.rows}  # ids must stay unique
        for i, r in enumerate(t.rows):
            free = i + 1 not in taken
            for j, v in enumerate(r):
                for w in (i + 1,) * free if j == 0 else ((0, 1) if j < 3 else ("a", "")):
                    if v is not None and w != v and len(str(w)) <= len(str(v)):
                        row = r[:j] + (w,) + r[j + 1 :]
                        rows = t.rows[:i] + [row] + t.rows[i + 1 :]
                        yield replace(case, tables=case.tables | {name: replace(t, rows=rows)})


def cost(case: Case) -> tuple:
    simple = sum(r[1:3].count(0) + r[3:].count("a") for t in case.tables.values() for r in t.rows)
    return (*case.size, -simple)


def cut_down(bench: Bench, case: Case, verdict: Verdict, budget: int, trail: list[str]) -> Case:
    """trail collects the query after every step that kept the failure."""
    blame = bench.culprits(case) if verdict.itself else []

    def still(c: Case) -> bool:
        nonlocal verdict
        now = judge(bench.results(c))
        if now != verdict and not (now and now.itself and verdict.how == EITHER):
            return False
        # Stay on the same bug: the rule blamed at the start must still be to blame.
        if blame and bench.duck.run(c.sql, without=blame[0]) != bench.duck.run(c.sql, False):
            return False
        verdict = now  # a shorter query that settles who is wrong must stay settled
        if not trail or trail[-1] != c.sql:
            trail.append(c.sql)
        return True

    small = shrink(case, simpler, cost, still, budget)
    # From here on the query is text of its own and no longer grows from the list of choices.
    free = replace(small, choices=[], spans=[], sql=render(parse(small.sql)))
    return shrink(free, simpler, cost, still, budget) if still(free) else small


def shape(sql: str) -> list[str]:
    left = sql
    found = []
    for w in WORDS:
        if re.search(rf"(?<![A-Z]){re.escape(w)}", left):
            found.append(w)
            left = left.replace(w, " ")
    return sorted(found)
