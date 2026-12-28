import { useEffect, useMemo, useState } from "react";

type Cell = string | number | null;
type Answer = Cell[][] | string;
interface Bug {
  name: string;
  title: string;
  url: string;
  status: string;
  cause: string;
  engine: string;
  wrong: string;
  by_hand: boolean;
  kind: string;
  how: string;
  rules: string[];
  sql: string;
  trail: string[];
  tables: Record<string, { rows: Cell[][]; keyed: boolean; churn: boolean }>;
  results: Record<string, Answer>;
  versions: Record<string, string>;
}
interface Hunt {
  name: string;
  versions: Record<string, string>;
  done: Record<string, number>;
}
interface Data {
  bugs: Bug[];
  hunts: Hunt[];
}

const NAMES: Record<string, string> = {
  duckdb: "DuckDB",
  "duckdb without optimizer": "DuckDB, optimizer off",
  sqlite: "SQLite",
  datafusion: "DataFusion",
};
const COLUMNS = ["id", "a", "b", "s"];
const n = (v: number) => v.toLocaleString("en-IN");

export function App() {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState(false);
  const [at, setAt] = useState(0);
  useEffect(() => {
    fetch(`${import.meta.env.BASE_URL}data.json`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then(setData, () => setError(true));
  }, []);
  if (error) return <p className="pad" role="alert">No data yet. Run: querybreaker site</p>;
  if (!data) return <p className="pad">Loading…</p>;
  const bug = data.bugs[at];
  const queries = data.hunts.reduce((s, h) => s + (h.done.queries ?? 0), 0);
  return (
    <>
      <header>
        <p className="brand">Querybreaker</p>
        <h1>Four answers, one of them wrong</h1>
        <p className="lead">
          Random SQL runs on several databases at once. When they disagree, the query is cut down
          until only the bug is left.
        </p>
      </header>
      <main>
        <nav aria-label="Bugs">
          {data.bugs.map((b, i) => (
            <button key={b.name} type="button" aria-pressed={i === at} onClick={() => setAt(i)}>
              <b>{b.title}</b>
              <span>{NAMES[b.engine]} {b.versions[b.engine]}. {b.status}</span>
            </button>
          ))}
        </nav>
        {bug && <Case key={bug.name} bug={bug} />}
        <section className="hunts">
          <h2>{n(queries)} queries tried</h2>
          <table>
            <thead>
              <tr><th>DuckDB</th><th>DataFusion</th><th>Queries</th><th>Disagreements</th></tr>
            </thead>
            <tbody>
              {data.hunts.map((h) => (
                <tr key={h.name}>
                  <td>{h.versions.duckdb}</td>
                  <td>{h.versions.datafusion ?? "not run"}</td>
                  <td>{n(h.done.queries ?? 0)}</td>
                  <td>{n(h.done.disagreements ?? 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        <section className="method">
          <h2>Why a disagreement is a bug</h2>
          <dl>
            <div>
              <dt>Every query has one right answer</dt>
              <dd>A LIMIT always follows a sort on all output columns. Nothing depends on the order of ties, on rounding, or on where NULLs sort.</dd>
            </div>
            <div>
              <dt>DuckDB is checked against itself</dt>
              <dd>The same query runs with the optimizer off. If the answers differ, one of them is wrong, and switching rules off one at a time names the rule involved.</dd>
            </div>
            <div>
              <dt>Other databases vote</dt>
              <dd>SQLite and DataFusion share no code with DuckDB. An engine is blamed only when every other one that can run the query agrees on a different answer.</dd>
            </div>
            <div>
              <dt>Shrinking cannot cheat</dt>
              <dd>A shorter query is kept only if the same engine is still wrong in the same way, and it still has one right answer.</dd>
            </div>
          </dl>
        </section>
      </main>
    </>
  );
}

function Case({ bug }: { bug: Bug }) {
  const [step, setStep] = useState(bug.trail.length - 1);
  const sql = bug.trail[step] ?? bug.sql;
  const last = step === bug.trail.length - 1;
  const engines = Object.entries(bug.results);
  const used = Object.entries(bug.tables).filter(([t]) => new RegExp(`\\b${t}\\b`).test(bug.sql));
  return (
    <section className="case">
      <div className="shrink">
        <label htmlFor="step">
          <span className="count">{sql.length}</span> characters
          <span className="soft">{last ? `, cut from ${bug.trail[0]!.length}` : `, step ${step + 1} of ${bug.trail.length}`}</span>
        </label>
        <input id="step" type="range" min={0} max={bug.trail.length - 1} value={step} onChange={(e) => setStep(Number(e.target.value))} />
        <Sql text={sql} />
      </div>
      {used.length > 0 && (
        <div className="data">
          {used.map(([name, t]) => (
            <table key={name}>
              <caption>
                {name}
                {t.keyed && ", id is the primary key"}
                {t.churn && ", after deleting two other rows"}
              </caption>
              <thead><tr>{COLUMNS.map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>
                {t.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}><Value v={c} /></td>)}</tr>)}
                {!t.rows.length && <tr><td colSpan={4}>empty table</td></tr>}
              </tbody>
            </table>
          ))}
        </div>
      )}
      <ul className="lineup">
        {engines.map(([name, a]) => {
          const guilty = name === bug.wrong;
          return (
            <li key={name} className={guilty ? "guilty" : ""}>
              <b>{NAMES[name]}</b>
              <Rows a={a} />
              <span>{guilty ? "Wrong" : typeof a === "string" ? "Cannot run this query" : ""}</span>
            </li>
          );
        })}
      </ul>
      <p className="cause">
        {bug.cause}{" "}
        {bug.rules.length > 0 && bug.wrong === bug.engine && <>Turning off any one of these DuckDB rules fixes it: {bug.rules.join(", ").replaceAll("_", " ")}. </>}
        {bug.by_hand && <>No other engine here can run this query, so the wrong side was worked out by hand. </>}
        {bug.url && <a href={bug.url}>Upstream report</a>}
      </p>
    </section>
  );
}

const Value = ({ v }: { v: Cell }) =>
  v === null ? <i className="null">NULL</i> : <>{typeof v === "string" ? `'${v}'` : v}</>;

function Rows({ a }: { a: Answer }) {
  if (typeof a === "string") return <div className="rows soft">–</div>;
  if (!a.length) return <div className="rows soft">no rows</div>;
  return (
    <div className="rows">
      {a.slice(0, 6).map((r, i) => (
        <div key={i}>{r.map((c, j) => <span key={j}><Value v={c} /></span>)}</div>
      ))}
      {a.length > 6 && <div className="soft">{a.length - 6} more</div>}
    </div>
  );
}

const WORDS = /\b(WITH|AS|SELECT|DISTINCT|FROM|LEFT|RIGHT|FULL|CROSS|ASOF|LATERAL|JOIN|ON|WHERE|GROUP|BY|ROLLUP|CUBE|GROUPING|SETS|HAVING|QUALIFY|ORDER|LIMIT|OFFSET|UNION|ALL|INTERSECT|EXCEPT|AND|OR|NOT|IN|IS|NULL|BETWEEN|EXISTS|CASE|WHEN|THEN|ELSE|END|OVER|PARTITION|FILTER|TRUE|ASC|DESC|NULLS|FIRST|LAST)\b/;

function Sql({ text }: { text: string }) {
  const parts = useMemo(() => text.split(WORDS), [text]);
  return (
    <pre className={text.length > 420 ? "long" : ""} tabIndex={0} aria-label="Query">
      {parts.map((p, i) => (i % 2 ? <b key={i}>{p}</b> : p))}
    </pre>
  );
}
