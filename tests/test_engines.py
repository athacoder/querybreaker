import duckdb

from querybreaker.engines import Duck
from querybreaker.generate import make
from querybreaker.judge import judge


def test_engine_comes_back_with_its_tables_after_a_fatal_error():
    duck = Duck()
    duck.load(make(3).tables)
    before = duck.run("SELECT * FROM t0")

    class Dying:
        def execute(self, sql):
            if sql.startswith("SELECT"):
                raise duckdb.FatalException("FATAL Error: Failed to bind column reference")

        def interrupt(self):
            pass

    duck.con = Dying()
    got = duck.run("SELECT * FROM t0")
    assert got.startswith("FatalException")
    assert duck.run("SELECT * FROM t0") == before
    rest = {"duckdb without optimizer": before, "sqlite": before}
    assert judge({"duckdb": got, **rest}).kind == "internal error"
