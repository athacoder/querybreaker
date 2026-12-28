import pytest

from querybreaker.choices import Choices
from querybreaker.engines import Duck, Lite
from querybreaker.generate import make, write
from querybreaker.trim import parse, pieces_removed, render, settled

SEEDS = range(60)


def test_same_seed_same_case():
    assert make(11) == make(11) and make(11).sql != make(12).sql


def test_choices_replay_exactly():
    for s in SEEDS:
        c = make(s)
        assert write(c.choices)[0] == c.sql


def test_any_list_of_numbers_is_a_query():
    duck = Duck()
    duck.load(make(0).tables)
    for s in SEEDS:
        ch = Choices(seed=s)
        sql, _ = write([ch.pick(50) for _ in range(s)])
        got = duck.run(sql, optimizer=False)
        assert isinstance(got, list) or "Conversion" in got or "Binder" in got, (sql, got)


@pytest.mark.parametrize("block", range(5))
def test_duckdb_without_optimizer_agrees_with_sqlite(block):
    """If the generator let a query have two right answers, these two would drift apart."""
    duck, lite, both = Duck(), Lite(), 0
    for s in range(block * 80, block * 80 + 80):
        c = make(s)
        duck.load(c.tables)
        lite.load(c.tables)
        a, b = duck.run(c.sql, optimizer=False), lite.run(c.sql)
        if isinstance(a, list) and isinstance(b, list):
            assert a == b, c.sql
            both += 1
    assert both > 40


def test_every_limit_is_settled_and_stays_so():
    limits = 0
    for s in range(200):
        sql = make(s).sql
        assert settled(parse(sql)), sql
        limits += " LIMIT " in sql
    assert limits > 30
    sql = next(make(s).sql for s in range(200) if " LIMIT " in make(s).sql)
    cut = list(pieces_removed(sql))
    assert cut and all(settled(parse(q)) for q in cut)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT x.a FROM t0 AS x ASOF JOIN t1 AS y ON x.a >= y.b",
        "SELECT x.a FROM t0 AS x ASOF JOIN (SELECT 1 AS id FROM t1) AS y ON x.a >= y.id",
        "SELECT a FROM t0 LIMIT 1",
        "SELECT a, b FROM t0 ORDER BY 1 LIMIT 1",
        "SELECT * FROM t0 ORDER BY 1 LIMIT 1",
        "SELECT * FROM (SELECT a, b FROM t0) x ORDER BY 1 LIMIT 1",
        "SELECT 1 FROM t0 WHERE a IN (SELECT a FROM t1 LIMIT 2)",
    ],
)
def test_unsettled_queries_are_refused(sql):
    assert not settled(parse(sql))


def test_null_order_is_always_written():
    for s in range(100):
        out = render(parse(make(s).sql))
        assert out.count("NULLS FIRST") + out.count("NULLS LAST") == make(s).sql.count("NULLS ")


def test_reducer_never_groups_by_a_number_or_filters_on_one():
    sql = (
        "SELECT x.a + 1 AS c0 FROM t0 AS x WHERE (x.a = 1 OR EXISTS (SELECT 1 FROM t1 AS y)) "
        "GROUP BY ROLLUP (x.a, x.b)"
    )
    cut = list(pieces_removed(sql))
    assert len(cut) > 8
    for q in cut:
        assert "ROLLUP (1" not in q and "WHERE 1" not in q and "OR 1" not in q, q


def test_newer_syntax_is_written_and_runs():
    duck, ran = Duck(), dict.fromkeys(("ASOF", "LATERAL", "QUALIFY"), 0)
    for s in range(1500):
        c = make(s)
        for word in ran:
            if word in c.sql and ran[word] < 3:
                duck.load(c.tables)
                ran[word] += isinstance(duck.run(c.sql, optimizer=False), list)
    assert min(ran.values()) == 3, ran


def test_aggregates_never_mention_an_outer_column():
    from sqlglot import exp

    checked = 0
    for s in range(400):
        for agg in parse(make(s).sql).find_all(exp.AggFunc):
            scope = agg.find_ancestor(exp.Select)
            here = {
                t.alias
                for t in scope.find_all(exp.Table, exp.Subquery, exp.Lateral)
                if t.find_ancestor(exp.Select) is scope and t.alias
            }
            whole = agg.parent if isinstance(agg.parent, exp.Filter) else agg
            for c in whole.find_all(exp.Column):
                if c.find_ancestor(exp.Select) is scope and c.table:
                    assert c.table in here, (whole.sql(), make(s).sql)
                    checked += 1
    assert checked > 200
