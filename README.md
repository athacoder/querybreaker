# Querybreaker

Finds SQL queries that a database answers wrongly, and cuts each one down until only the bug is left.

It writes random queries, runs them on DuckDB, DuckDB with its optimizer switched off, SQLite and
DataFusion, and looks at any query on which they disagree. In 75,657 queries it found 58
disagreements. The ones I traced come down to six bugs:

| Bug | Where | Upstream |
|---|---|---|
| The sum of no rows comes back as 0, not NULL | DataFusion 56.0.0 | [datafusion#28779](https://github.com/apache/datafusion/issues/28779), fixed 28 Dec 2026, not released yet |
| A filter on a total lets the row through | DataFusion 56.0.0 | [datafusion#26545](https://github.com/apache/datafusion/issues/26545), fix planned for 57 |
| `EXISTS` over an outer join says no when rows exist | DuckDB 2.0.1 | [duckdb#30364](https://github.com/duckdb/duckdb/issues/30364), right in the nightly build |
| Two similar subqueries get one shared answer | DuckDB 2.0.1 and nightly | [duckdb#28432](https://github.com/duckdb/duckdb/issues/28432), fix proposed |
| With the optimizer off, an `ASOF` join matches a NULL | DuckDB 1.1.1 | right in 2.0.1 |
| `ROLLUP` over two equal columns counts one level twice | DuckDB 1.1.1 | right in 2.0.1 |

**None of these is a new discovery.** The first four had already been reported by others when I
looked. They show the tool finds real bugs that matter in current versions, without being told
where to look. The hunt on 1.1.1 also hit an internal error that I did not trace.

```sql
-- DuckDB 2.0.1 returns no rows. The right answer is one row for each row of t0.
SELECT x1.s FROM t0 AS x1
WHERE EXISTS (SELECT 1 FROM t2 AS x2 RIGHT JOIN t0 AS x3 ON x2.id IS NULL)
```

## Try it

```
python -m venv .venv
.venv/Scripts/pip install -e .[dev]
.venv/Scripts/querybreaker replay                      # run the saved bugs on the installed versions
.venv/Scripts/querybreaker hunt --seconds 60           # look for more
.venv/Scripts/querybreaker site && npm --prefix web install && npm --prefix web run build
.venv/Scripts/querybreaker serve                       # http://127.0.0.1:8803
```

`replay` exits with 1 while any saved bug is still wrong, so it can check an upgrade.

## How it works

**Every query has one right answer.** `generate.py` never writes a query whose result may differ
between correct databases: `LIMIT` only follows a sort on all output columns, nothing depends on
the order of ties, numbers are whole, and NULL order is always spelled out. An early version let an
aggregate use only a column of an outer query. SQL moves such an aggregate to the outer query, not
every database does, and that false alarm is now a rule with a test.

**Who is wrong.** If DuckDB's two answers differ, one of them is wrong, and the other databases
decide which. When none of them can run the query, the tool says so and refuses to save the bug
until someone works it out. That matters: in the `ASOF` case the optimized plan was the right one.

**Which rule.** DuckDB can switch off optimizer rules one at a time. The rules that change the
answer when switched off are listed with each bug.

**Shrinking.** A query is stored as the list of random choices that made it, so removing choices
always gives a valid query. Once that stops helping, parts of the parsed SQL are removed. A shorter
query is kept only if the same engine is wrong in the same way and the same rule is to blame.

**Crashes.** Each worker is its own process. If a query kills or hangs it, the query is written
down and a new worker carries on after it.

## Limits

- Only queries all four can parse get all four votes. `ASOF` joins, `GROUPING SETS`, `QUALIFY` and
  `LATERAL` do not run on SQLite, so disagreements there are listed as unsettled.
- A bug that every engine shares would not be seen.
- Tables have at most a few rows. Bugs that need large data, spilling or many threads are out of reach.
- Disagreements are grouped by the rule to blame or by the shape of the query, so one bug can
  appear as several groups. I read the shortest query of each group, not all 58.

[SQLancer](https://github.com/sqlancer/sqlancer) is the best-known tool in this area and supports far more
databases. This project is smaller: it compares engines directly, names the rule, and shows the
shrinking step by step.

## Tests

`pytest -n 5` runs 40 tests. They plant bugs in DuckDB's answers and check that each is found,
blamed on the right rule and cut to under 150 characters.
