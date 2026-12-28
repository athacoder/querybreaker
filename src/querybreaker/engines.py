"""Run one case on several engines and turn every result into the same plain form."""

from __future__ import annotations

import sqlite3
import threading
from decimal import Decimal

import duckdb

from .generate import COLUMNS, Table

SQL_TYPE = {"int": "INTEGER", "str": "VARCHAR"}
Result = list | str  # sorted rows, or an error message


def cell(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, Decimal | float) and v == int(v):
        return int(v)
    return v


def tidy(rows) -> list:
    return sorted((tuple(cell(v) for v in r) for r in rows), key=repr)


def literal(v) -> str:
    return "NULL" if v is None else f"'{v}'" if isinstance(v, str) else str(v)


def setup_sql(tables: dict[str, Table], *, replace: str = "") -> list[str]:
    out = []
    for name, t in tables.items():
        cols = ", ".join(
            f"{c} {SQL_TYPE[k]}{' PRIMARY KEY' if t.keyed and c == 'id' else ''}"
            for c, k in COLUMNS
        )
        out.append(f"CREATE {replace}TABLE {name} ({cols})")
        rows = list(t.rows) + ([(99, 9, -9, "z"), (98, None, 9, "")] if t.churn else [])
        if rows:
            body = ", ".join(f"({', '.join(map(literal, r))})" for r in rows)
            out.append(f"INSERT INTO {name} VALUES {body}")
        if t.churn:
            out.append(f"DELETE FROM {name} WHERE id > 90")
    return out


class Duck:
    def __init__(self):
        self.tables: dict[str, Table] = {}
        self.con = duckdb.connect(config={"threads": 2})
        self.version = duckdb.__version__

    def load(self, tables: dict[str, Table]) -> None:
        self.tables = tables
        for s in setup_sql(tables, replace="OR REPLACE "):
            self.con.execute(s)

    def run(self, sql: str, optimizer: bool = True, without: str = "") -> Result:
        self.con.execute(f"PRAGMA {'enable' if optimizer else 'disable'}_optimizer")
        self.con.execute(f"SET disabled_optimizers = '{without}'")
        timer = threading.Timer(5, self.con.interrupt)
        timer.start()
        try:
            return tidy(self.con.execute(sql).fetchall())
        except duckdb.Error as e:
            try:
                self.con.execute("SELECT 1")
            except duckdb.Error:  # some errors take the whole database with them
                self.con = duckdb.connect(config={"threads": 2})
                self.load(self.tables)
            return f"{type(e).__name__}: {e}"
        finally:
            timer.cancel()

    def rules(self) -> list[str]:
        return [r[0] for r in self.con.execute("SELECT name FROM duckdb_optimizers()").fetchall()]


class Lite:
    version = sqlite3.sqlite_version

    def load(self, tables: dict[str, Table]) -> None:
        self.con = sqlite3.connect(":memory:")
        for s in setup_sql(tables):
            self.con.execute(s)

    def run(self, sql: str) -> Result:
        steps = 0

        def stop() -> int:
            nonlocal steps
            steps += 1
            return steps > 200

        self.con.set_progress_handler(stop, 100_000)
        try:
            return tidy(self.con.execute(sql).fetchall())
        except sqlite3.Error as e:
            return f"{type(e).__name__}: {e}"


class Fusion:
    def __init__(self):
        import datafusion

        self.df = datafusion
        self.version = datafusion.__version__

    def load(self, tables: dict[str, Table]) -> None:
        import pyarrow as pa

        kinds = {"int": pa.int32(), "str": pa.string()}
        self.batches = {}
        for name, t in tables.items():
            cols = list(zip(*t.rows, strict=True)) or [[] for _ in COLUMNS]
            self.batches[name] = pa.record_batch(
                {c: pa.array(list(v), kinds[k]) for (c, k), v in zip(COLUMNS, cols, strict=True)}
            )

    def run(self, sql: str, plain: bool = False) -> Result:
        """plain skips the logical optimizer passes and works in one partition."""
        cfg = self.df.SessionConfig({"datafusion.execution.batch_size": "4096" if plain else "2"})
        cfg = cfg.with_target_partitions(1 if plain else 3)
        if plain:
            cfg = cfg.set("datafusion.optimizer.max_passes", "0")
        ctx = self.df.SessionContext(cfg)
        for name, b in self.batches.items():
            ctx.register_record_batches(name, [[b]])
        try:
            got = ctx.sql(sql).collect()
            return tidy(
                r for b in got for r in zip(*(c.to_pylist() for c in b.columns), strict=True)
            )
        except BaseException as e:  # a Rust panic arrives as BaseException
            if isinstance(e, KeyboardInterrupt | SystemExit):
                raise
            return f"{type(e).__name__}: {e}"
