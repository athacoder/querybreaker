"""Cut a failing query down by removing pieces of its syntax tree."""

from __future__ import annotations

from collections.abc import Iterator

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.generator import Generator


def _ordered(self, e: exp.Ordered) -> str:
    # NULL order differs between engines when left out, so it is always written.
    way = "DESC" if e.args.get("desc") else "ASC"
    return f"{self.sql(e, 'this')} {way} NULLS {'FIRST' if e.args.get('nulls_first') else 'LAST'}"


TRUTH = exp.Predicate | exp.Connector | exp.Not | exp.Boolean
GROUPING = exp.Group | exp.Rollup | exp.Cube | exp.GroupingSets | exp.Tuple


class Plain(Dialect):
    class Generator(Generator):
        TRANSFORMS = {**Generator.TRANSFORMS, exp.Ordered: _ordered}


def render(tree: exp.Expression) -> str:
    return tree.sql(dialect=Plain)


def parse(sql: str) -> exp.Expression:
    return sqlglot.parse_one(sql, dialect="duckdb")


def width(q: exp.Expression) -> int | None:
    """Number of output columns, or None if it cannot be told."""
    if isinstance(q, exp.Subquery):
        return width(q.this)
    if isinstance(q, exp.SetOperation):
        return width(q.this)
    if not isinstance(q, exp.Select):
        return None
    if any(isinstance(p, exp.Star) for p in q.expressions):
        source = q.args.get("from_") or q.args.get("from")
        inner = source.this if source else None
        if len(q.expressions) == 1 and not q.args.get("joins") and isinstance(inner, exp.Subquery):
            return width(inner)
        return None
    return len(q.expressions)


def _one_nearest(j: exp.Join) -> bool:
    """An ASOF join has one answer only when its inequality is on a column without ties."""
    on = j.args.get("on")
    if not isinstance(j.this, exp.Table) or on is None:
        return False
    ways = [c for c in on.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE)]
    return len(ways) == 1 and ways[0].expression.sql() == f"{j.this.alias}.id"


def settled(tree: exp.Expression) -> bool:
    """Every LIMIT must follow a sort on all output columns, or the answer is a matter of luck."""
    for j in tree.find_all(exp.Join):
        if j.args.get("method") == "ASOF" and not _one_nearest(j):
            return False
    for q in tree.find_all(exp.Query):
        if not (q.args.get("limit") or q.args.get("offset")):
            continue
        order = q.args.get("order")
        if not order:
            return False
        at = {k.this.this for k in order.expressions if isinstance(k.this, exp.Literal)}
        n = width(q)
        if n is None or at != {str(i + 1) for i in range(n)}:
            return False
    return True


def _edits(tree: exp.Expression) -> Iterator[exp.Expression]:
    """Whole trees with one piece removed. Each works on its own copy."""
    count = len(list(tree.walk()))

    def at(i: int) -> tuple[exp.Expression, exp.Expression]:
        copy = tree.copy()
        return copy, list(copy.walk())[i]

    for i in range(count):
        _, node = at(i)
        if isinstance(node, exp.Query):
            for part in (
                "where",
                "having",
                "distinct",
                "with_",
                "with",
                "group",
                "limit",
                "offset",
            ):
                if node.args.get(part):
                    copy, n = at(i)
                    n.set(part, None)
                    if part == "limit":
                        n.set("order", None)
                        n.set("offset", None)
                    yield copy
            for part in ("joins", "expressions"):
                many = node.args.get(part) or []
                for j in range(len(many)):
                    if part == "expressions" and len(many) < 2:
                        break
                    copy, n = at(i)
                    n.set(part, n.args[part][:j] + n.args[part][j + 1 :])
                    yield copy
            if node.args.get("order") and node.args.get("limit") and len(node.expressions) > 1:
                # A limited query sorts by every column, so column and sort key go together.
                copy, n = at(i)
                n.set("expressions", n.expressions[:-1])
                n.args["order"].set("expressions", n.args["order"].expressions[:-1])
                yield copy
            if isinstance(node, exp.SetOperation):
                for side in ("this", "expression"):
                    yield from _swap(at, i, lambda n, side=side: n.args[side])
            source = node.args.get("from_") or node.args.get("from")
            if isinstance(node, exp.Select) and source:
                inner = source.this
                if isinstance(inner, exp.Subquery) and isinstance(inner.this, exp.Query):

                    def lift(n):
                        q = (n.args.get("from_") or n.args.get("from")).this.this.copy()
                        for part in ("order", "limit", "offset"):
                            if n.args.get(part) and not q.args.get(part):
                                q.set(part, n.args[part].copy())
                        return q

                    yield from _swap(at, i, lift)
        elif isinstance(node, exp.Group):
            for part in ("expressions", "grouping_sets", "rollup", "cube"):
                many = node.args.get(part) or []
                for j in range(len(many)):
                    copy, n = at(i)
                    n.set(part, n.args[part][:j] + n.args[part][j + 1 :])
                    yield copy
        elif isinstance(node, exp.In | exp.Rollup | exp.Cube | exp.Partition | exp.Tuple):
            many = node.expressions
            for j in range(len(many) if len(many) > 1 else 0):
                copy, n = at(i)
                n.set("expressions", n.expressions[:j] + n.expressions[j + 1 :])
                yield copy
        elif isinstance(node, exp.Join):
            if node.args.get("side") or node.args.get("kind"):
                copy, n = at(i)
                n.set("side", None)
                if n.args.get("kind") != "CROSS":
                    n.set("kind", None)
                yield copy
        elif isinstance(node, exp.Subquery) and isinstance(node.parent, exp.From | exp.Join):
            copy, n = at(i)
            n.replace(exp.to_table("t0", alias=node.alias))
            yield copy
        elif isinstance(node, exp.Window):
            for part in ("partition_by", "order", "spec"):
                if node.args.get(part):
                    copy, n = at(i)
                    n.set(part, None)
                    yield copy
        if isinstance(node.parent, exp.Window | exp.Filter) and node.arg_key == "this":
            continue  # only a function can stand before OVER or FILTER
        if (
            not isinstance(node, exp.Condition)
            or isinstance(
                node, exp.If | exp.Column | exp.Literal | exp.Null | exp.Star | exp.Boolean
            )
            or isinstance(node.parent, exp.Ordered | exp.Limit | exp.Offset | GROUPING)
        ):
            continue
        # A condition may only become a condition, and a value only a value. Engines disagree
        # about anything looser, and a number inside GROUP BY means a position to some of them.
        same = [k for k in node.iter_expressions() if isinstance(k, exp.Condition)]
        for j, k in enumerate(same):
            if isinstance(k.unnest(), TRUTH) == isinstance(node.unnest(), TRUTH):

                def child(n, j=j):
                    return [k for k in n.iter_expressions() if isinstance(k, exp.Condition)][j]

                yield from _swap(at, i, child)
        for text in ("TRUE",) if isinstance(node.unnest(), TRUTH) else ("1", "'a'"):
            if len(text) < len(render(node)):
                yield from _swap(at, i, lambda n, text=text: parse(f"SELECT {text}").expressions[0])


def _swap(at, i: int, pick) -> Iterator[exp.Expression]:
    copy, n = at(i)
    new = pick(n).copy()
    if n.parent is None:
        yield new
    else:
        n.replace(new)
        yield copy


def pieces_removed(sql: str) -> Iterator[str]:
    """Shorter queries, each with one part of sql gone."""
    for tree in _edits(parse(sql)):
        if isinstance(tree, exp.Query) and settled(tree):
            try:
                yield render(tree)
            except (ValueError, TypeError, AttributeError):
                continue
