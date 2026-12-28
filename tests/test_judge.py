import json

import pytest

from querybreaker import hunt as hunt_module
from querybreaker.engines import Duck, setup_sql
from querybreaker.generate import make
from querybreaker.hunt import collect, examine, hunt, unpack
from querybreaker.judge import EITHER, OPTIMIZED, PLAIN, Bench, judge

R, S = [(1,)], [(2,)]


@pytest.mark.parametrize(
    "got, engine, kind",
    [
        ((R, R, R, R), None, None),
        ((R, S, S, S), "duckdb", "wrong rows"),
        ((S, S, R, R), "duckdb", "wrong rows"),
        ((R, R, R, S), "datafusion", "wrong rows"),
        ((R, R, S, R), "sqlite", "wrong rows"),
        ((R, R, "no such function", S), "unsettled", "wrong rows"),
        ((R, R, S, "not supported"), None, None),
        (("InternalException: INTERNAL Error: x", R, R, R), "duckdb", "internal error"),
        (("Binder Error", "Binder Error", R, R), None, None),
        ((R, R, S, [(3,)]), None, None),
    ],
)
def test_who_is_wrong(got, engine, kind):
    keys = ("duckdb", "duckdb without optimizer", "sqlite", "datafusion")
    v = judge(dict(zip(keys, got, strict=True)))
    assert (v and v.engine, v and v.kind) == (engine, kind)


def break_optimizer(monkeypatch, word: str):
    """Plant a bug: with the optimizer on, queries holding this word lose their last row."""
    real = Duck.run

    def run(self, sql, optimizer=True, without=""):
        got = real(self, sql, optimizer, without)
        bad = optimizer and without != "top_n" and word in sql and isinstance(got, list)
        return got[:-1] if bad else got

    monkeypatch.setattr(Duck, "run", run)


@pytest.mark.parametrize("word", ["LEFT JOIN", "EXISTS", "UNION", "COUNT("])
def test_planted_bug_is_found_named_and_cut_down(monkeypatch, word):
    break_optimizer(monkeypatch, word)
    bench = Bench(fusion=False)
    for seed in range(400):
        case = make(seed)
        if judge(bench.results(case)):
            break
    f = examine(bench, seed, case, budget=1500)
    assert f["engine"] == "duckdb" and "top_n" in f["rules"]
    assert word in f["sql"] and len(f["sql"]) < 150, f["sql"]
    # A saved finding must still fail when it is read back.
    assert judge(bench.results(unpack(json.loads(json.dumps(f))))) is not None


def test_clean_engines_give_no_finding(monkeypatch):
    real = Duck.run
    monkeypatch.setattr(
        Duck, "run", lambda self, sql, optimizer=True, without="": real(self, sql, False)
    )
    bench = Bench(fusion=False)
    assert [s for s in range(150) if judge(bench.results(make(s)))] == []


def test_deleted_rows_and_keys_change_nothing_visible():
    case = next(c for c in map(make, range(99)) if c.tables["t0"].churn and c.tables["t0"].rows)
    duck = Duck()
    duck.load(case.tables)
    assert len(duck.run("SELECT * FROM t0")) == len(case.tables["t0"].rows)
    assert any("DELETE" in s for s in setup_sql(case.tables))


@pytest.mark.parametrize("how", ["os._exit(3)", "time.sleep(99)"])
def test_a_dead_or_stuck_worker_costs_one_query(tmp_path, monkeypatch, how):
    crashy = tmp_path / "crashy.py"
    crashy.write_text(
        "import os, time\nimport querybreaker.hunt as h\nreal = h.make\n"
        f"def make(seed):\n    if seed == 6:\n        {how}\n    return real(seed)\n"
        "h.make = make\nwork = h.work\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(hunt_module, "WORKER", "from crashy import work")
    monkeypatch.setattr(hunt_module, "STALL", 7)  # above the engines' own 5 second limit
    said = []
    hunt(tmp_path / "out", 14, 2, 0, False, 0, said.append)
    r = collect(tmp_path / "out")
    why = "exit code 3" if "exit" in how else "stopped answering"
    assert [c["crash"] for c in r["crashes"]] == [6] and why in said[0]
    assert r["done"]["queries"] > 20


def test_the_other_engines_decide_which_side_of_duckdb_is_wrong():
    def how(on, off, **others):
        return judge({"duckdb": on, "duckdb without optimizer": off, **others}).how

    a, b = [(1,)], []
    assert how(a, b, sqlite=b, datafusion=b) == OPTIMIZED
    assert how(a, b, sqlite=a, datafusion="Error: cannot run it") == PLAIN
    assert how(a, b, sqlite=a, datafusion=b) == EITHER
    assert how(a, b, sqlite="Error: cannot run it") == EITHER
