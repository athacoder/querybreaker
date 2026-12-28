"""Run many random queries in separate processes, so a crash costs one query and not the hunt."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .generate import Case, Table, make
from .judge import Bench, broke, cut_down, judge, shape

WORKER = "from querybreaker.hunt import work"
STALL = 60  # seconds without a finished query before a worker is stopped


def pack(case: Case) -> dict:
    return {"sql": case.sql, "choices": case.choices,
            "tables": {n: asdict(t) for n, t in case.tables.items()}}  # fmt: skip


def unpack(d: dict) -> Case:
    tables = {
        n: Table([tuple(r) for r in t["rows"]], t["keyed"], t["churn"])
        for n, t in d["tables"].items()
    }
    return Case(d["choices"], tables, d["sql"])


def examine(bench: Bench, seed: int, case: Case, budget: int) -> dict | None:
    verdict = judge(bench.results(case))
    if verdict is None:
        return None
    trail = [case.sql]
    small = cut_down(bench, case, verdict, budget, trail) if budget else case
    results = bench.results(small)
    verdict = judge(results) or verdict
    blame = bench.culprits(small) if verdict.itself else []
    return {
        "seed": seed,
        **asdict(verdict),
        "rules": blame,
        "shape": shape(small.sql),
        "results": results,
        "trail": trail,
        **pack(small),
    }


def group(f: dict) -> str:
    """Findings that probably share a cause."""
    if f["kind"] == "internal error":
        text = next(r for r in f["results"].values() if broke(r))
        return f"{f['engine']}: {text.splitlines()[0][:120]}"
    return f"{f['engine']}: {'+'.join(f['rules']) or '+'.join(f['shape'])}"


def work(start: int, step: int, seconds: float, out: Path, fusion: bool, budget: int) -> None:
    bench = Bench(fusion)
    seen: Counter = Counter()
    done = Counter()
    seed, end = start, time.time() + seconds
    mark = out.with_suffix(".at")
    with out.open("a", encoding="utf-8") as f:
        while time.time() < end:
            mark.write_text(str(seed))
            case = make(seed)
            got = bench.results(case)
            done["queries"] += 1
            done.update(k for k, v in got.items() if isinstance(v, list))
            v = judge(got)
            if v:
                blame = bench.culprits(case) if v.itself else shape(case.sql)
                key = f"{v}{blame}"
                seen[key] += 1
                # The same rule blamed over and over is the same bug; shrink a few, count the rest.
                if seen[key] <= 3:
                    found = examine(bench, seed, case, budget)
                    if found:
                        f.write(json.dumps(found) + "\n")
                        f.flush()
                done["disagreements"] += 1
            seed += step
        f.write(json.dumps({"done": dict(done), "versions": bench.versions, "next": seed}) + "\n")
    mark.unlink()


def hunt(
    out: Path, seconds: float, workers: int, start: int, fusion: bool, budget: int, say
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    end = time.time() + seconds

    def launch(i: int, seed: int) -> subprocess.Popen:
        code = (
            f"import sys; from pathlib import Path; {WORKER}; "
            f"work({seed}, {workers}, {max(1.0, end - time.time())}, "
            f"Path(sys.argv[1]), {fusion}, {budget})"
        )
        return subprocess.Popen([sys.executable, "-c", code, str(out / f"{i}.jsonl")],
                                stderr=(out / f"{i}.err").open("a"))  # fmt: skip

    running = {i: launch(i, start + i) for i in range(workers)}
    while running:
        time.sleep(0.5)
        for i, p in list(running.items()):
            mark = out / f"{i}.at"
            stalled = mark.exists() and time.time() - mark.stat().st_mtime > STALL + budget / 5
            if p.poll() is None and not stalled:
                continue
            if p.poll() is None:
                p.kill()
                p.wait()
            if p.returncode == 0 and not stalled:
                del running[i]
                continue
            # The worker died on this seed: write it down and carry on after it.
            seed = int(mark.read_text() or 0) if mark.exists() else start + i
            mark.unlink(missing_ok=True)  # or the next worker looks stalled before it starts
            why = "stopped answering" if stalled else f"process died, exit code {p.returncode}"
            with (out / f"{i}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"crash": seed, "why": why, "sql": make(seed).sql}) + "\n")
            say(f"seed {seed}: {why}")
            if time.time() < end - 2:
                running[i] = launch(i, seed + workers)
            else:
                del running[i]


def collect(out: Path) -> dict:
    """One entry per group, keeping the shortest case."""
    done, versions, crashes = Counter(), {}, []
    groups: dict[str, dict] = {}
    for p in sorted(out.glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            if "done" in d:
                done.update(d["done"])
                versions = d["versions"]
            elif "crash" in d:
                crashes.append(d)
            else:
                if v := judge(d["results"]):
                    d.update(asdict(v))
                g = groups.setdefault(group(d), {"group": group(d), "count": 0, "best": d})
                g["count"] += 1
                if len(d["sql"]) < len(g["best"]["sql"]):
                    g["best"] = d
    found = sorted(groups.values(), key=lambda g: (g["best"]["engine"], -g["count"]))
    return {"versions": versions, "done": dict(done), "crashes": crashes, "groups": found}
