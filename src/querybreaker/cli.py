"""Finds SQL queries that make DuckDB and DataFusion return wrong answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

BUGS = Path("bugs")
app = typer.Typer(no_args_is_help=True, add_completion=False, help=__doc__)


@app.command()
def hunt(
    seconds: float = 60,
    workers: int = 6,
    start: Annotated[
        int, typer.Option(help="First seed. The same seeds give the same queries.")
    ] = 0,
    out: Path = Path("runs/latest"),
    fusion: Annotated[bool, typer.Option(help="Include DataFusion.")] = True,
    budget: Annotated[int, typer.Option(help="Tries allowed to shrink each find.")] = 600,
) -> None:
    """Run random queries and keep the ones an engine gets wrong."""
    from .hunt import collect
    from .hunt import hunt as run

    if out.exists() and any(out.glob("*.jsonl")):
        typer.echo(f"error: {out} already holds a hunt. Choose another --out.", err=True)
        raise typer.Exit(1)
    run(out, seconds, workers, start, fusion, budget, typer.echo)
    r = collect(out)
    (out / "report.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
    typer.echo(f"{r['done']} {r['versions']}")
    for g in r["groups"]:
        b = g["best"]
        typer.echo(f"\n{g['count']}x {g['group']}  (seed {b['seed']}, {b['how']})\n  {b['sql']}")
        for n, t in b["tables"].items():
            if n in b["sql"]:
                flags = " keyed" * t["keyed"] + " churn" * t["churn"]
                typer.echo(f"    {n}{flags}: {t['rows']}")
        for k, v in b["results"].items():
            typer.echo(f"    {k}: {str(v)[:160]}")


@app.command()
def keep(
    seed: int,
    name: str,
    title: str,
    url: Annotated[str, typer.Option(help="Upstream report.")] = "",
    status: Annotated[str, typer.Option(help="What upstream says about it.")] = "",
    cause: str = "",
    wrong: Annotated[
        str, typer.Option(help="Who is wrong, checked by hand, when no engine can settle it.")
    ] = "",
    folder: Path = BUGS,
    fusion: Annotated[bool, typer.Option(help="Include DataFusion.")] = True,
) -> None:
    """Shrink one seed as far as it goes and save it with its upstream report."""
    from .generate import make
    from .hunt import examine
    from .judge import EITHER, PLAIN, Bench

    bench = Bench(fusion)
    found = examine(bench, seed, make(seed), budget=6000)
    if found is None:
        typer.echo(f"error: every engine gives the same answer for seed {seed}", err=True)
        raise typer.Exit(1)
    if found["how"] == EITHER and wrong not in found["results"]:
        typer.echo(f"error: {EITHER}. Work it out and pass --wrong", err=True)
        raise typer.Exit(1)
    side = "duckdb without optimizer" if found["how"] == PLAIN else found["engine"]
    known = {"wrong": side if found["how"] != EITHER else wrong, "by_hand": found["how"] == EITHER}
    known |= {"name": name, "title": title, "url": url, "status": status, "cause": cause}
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(
        json.dumps({**known, "versions": bench.versions, **found}, indent=1), encoding="utf-8"
    )
    typer.echo(f"{len(found['trail'][0])} to {len(found['sql'])} characters\n{found['sql']}")


@app.command()
def replay(folder: Path = BUGS, fusion: bool = True) -> None:
    """Run every saved bug on the engines installed here. Exits 1 if any is still wrong."""
    from .hunt import unpack
    from .judge import Bench, judge

    bench, wrong = Bench(fusion), 0
    typer.echo(" ".join(f"{k} {v}" for k, v in bench.versions.items()))
    for p in sorted(folder.glob("*.json")):
        b = json.loads(p.read_text(encoding="utf-8"))
        v = judge(bench.results(unpack(b)))
        wrong += v is not None
        typer.echo(
            f"{'WRONG' if v else 'right'}  {b['name']}{f': {v.engine}, {v.how}' if v else ''}"
        )
    if wrong:
        raise typer.Exit(1)


@app.command()
def site(
    folder: Path = BUGS,
    hunts: Annotated[Path, typer.Option(help="Folder of saved hunt reports.")] = Path("results"),
    out: Path = Path("web/public/data.json"),
) -> None:
    """Write the file the website reads."""
    bugs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]
    bugs.sort(key=lambda b: (not b["url"], len(b["sql"])))
    totals = []
    for p in sorted(hunts.glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        totals.append({"name": p.stem, "versions": r["versions"], "done": r["done"]})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"bugs": bugs, "hunts": totals}), encoding="utf-8")
    typer.echo(f"{len(bugs)} bugs, {len(totals)} hunts, wrote {out}")


@app.command()
def serve(port: int = 8803, folder: Path = Path("web/dist")) -> None:
    """Open the built website on this computer only."""
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    if not (folder / "index.html").exists():
        typer.echo(f"error: {folder} is not built. Run: npm --prefix web run build", err=True)
        raise typer.Exit(1)
    typer.echo(f"http://127.0.0.1:{port}")
    handler = partial(SimpleHTTPRequestHandler, directory=folder)
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()


if __name__ == "__main__":
    app()
