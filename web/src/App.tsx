import { useEffect, useState } from "react";
import { decide, getRun, listRuns, startRun } from "./api";
import type { Decision, Profile, Run, RunSummary, Status } from "./api";
import ApprovalPanel from "./components/ApprovalPanel";

const statusText: Record<Status, string> = {
  running: "Running", interrupted: "Awaiting review",
  completed: "Completed", failed: "Error",
};
const profileText: Record<Profile, string> = {
  baseline: "Strong model", cheap_tools: "Tools and fast model",
  hybrid_cached: "Hybrid with cache",
};

function message(error: unknown) {
  return error instanceof Error ? error.message : "Could not complete the request";
}

export default function App() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [id, setId] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [diff, setDiff] = useState("");
  const [profile, setProfile] = useState<Profile>("cheap_tools");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [reconnecting, setReconnecting] = useState(false);

  useEffect(() => {
    let active = true;
    listRuns().then((items) => { if (active) setRuns(items); })
      .catch((caught: unknown) => { if (active) setError(message(caught)); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!id) return;
    let active = true;
    let sequence = 0;
    let source: EventSource | undefined;
    const refresh = () => {
      const request = ++sequence;
      getRun(id).then((snapshot) => {
        if (!active || request !== sequence) return;
        setRun(snapshot);
        setRuns((items) => [snapshot, ...items.filter((item) => item.thread_id !== id)]);
        if (snapshot.status === "completed" || snapshot.status === "failed") {
          source?.close();
          setReconnecting(false);
        }
      }).catch((caught: unknown) => {
        if (active && request === sequence) setError(message(caught));
      });
    };
    source = new EventSource(`/api/runs/${id}/events`);
    source.addEventListener("status", refresh);
    source.onopen = () => { if (active) { setReconnecting(false); refresh(); } };
    source.onerror = () => { if (active) { setReconnecting(true); refresh(); } };
    refresh();
    return () => { active = false; source?.close(); };
  }, [id]);

  async function submit() {
    setPending(true); setError(undefined);
    try {
      const accepted = await startRun(diff, profile);
      setRun(null); setReconnecting(false); setId(accepted.thread_id);
    } catch (caught) {
      setError(message(caught));
    } finally {
      setPending(false);
    }
  }

  async function review(decision: Decision) {
    if (!run || pending) return;
    setPending(true); setError(undefined);
    try {
      const snapshot = await decide(run.thread_id, decision);
      setRun(snapshot);
      setRuns((items) => items.map((item) => item.thread_id === snapshot.thread_id ? snapshot : item));
    } catch (caught) {
      setError(message(caught));
    } finally {
      setPending(false);
    }
  }

  return <>
    <header className="mast"><div className="mast-inner">
      <span className="mark" aria-hidden="true" />
      <span>PR and SQL Auditor</span>
      <span className="mast-label">Local review</span>
    </div></header>
    <div className="layout">
      <aside aria-label="Recent audits">
        <div className="aside-title"><h2>Audits</h2>
          <button className="secondary" disabled={pending} onClick={() => {
            setId(null); setRun(null); setError(undefined); setReconnecting(false);
          }}>New</button>
        </div>
        {runs.length === 0 ? <p className="muted">No audits yet.</p> : <ul className="runs">
          {runs.map((item) => <li key={item.thread_id}><button
            className="run-link" aria-current={id === item.thread_id ? "true" : undefined}
            disabled={pending} onClick={() => {
              if (id === item.thread_id) return;
              setRun(null); setError(undefined); setReconnecting(false); setId(item.thread_id);
            }}>
            <span className="mono">{item.thread_id.slice(0, 8)}</span>
            <span>{statusText[item.status]}</span>
          </button></li>)}
        </ul>}
      </aside>

      <main>
        {error && <p className="error" role="alert">{error}</p>}
        {!id ? <div className="workspace">
          <h1>New audit</h1>
          <p className="intro">Paste the pull request diff to review changes and test migrations in PostgreSQL.</p>
          <form className="start" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
            <label htmlFor="diff">Git diff</label>
            <textarea id="diff" placeholder="diff --git a/migrations/001.sql b/migrations/001.sql"
              value={diff} onChange={(event) => setDiff(event.target.value)} rows={12}
              spellCheck={false} maxLength={150000} required disabled={pending} />
            <div className="start-bottom">
              <div><label htmlFor="profile">Profile</label>
                <select id="profile" value={profile} disabled={pending}
                  onChange={(event) => setProfile(event.target.value as Profile)}>
                  {Object.entries(profileText).map(([value, label]) =>
                    <option key={value} value={value}>{label}</option>)}
                </select>
              </div>
              <button disabled={pending || !diff.trim()}>{pending ? "Starting…" : "Start audit"}</button>
            </div>
          </form>
        </div> : !run ? <p role="status">Loading audit…</p> : <article className="workspace">
          <div className="run-head">
            <h1>Audit <span className="mono">{run.thread_id.slice(0, 8)}</span></h1>
            <span className={`status ${run.status}`} role="status">{statusText[run.status]}</span>
          </div>
          <p className="muted">{profileText[run.config_profile]}</p>
          {reconnecting && <p role="status">Reconnecting to live updates…</p>}
          {run.error && <p className="error" role="alert">{run.error}</p>}
          {run.proposal && <section className="section">
            <h2>Proposal</h2><p>{run.proposal.summary}</p>
            {run.proposal.patch && <pre>{run.proposal.patch}</pre>}
          </section>}
          {run.status === "interrupted" && <ApprovalPanel key={run.thread_id} run={run}
            pending={pending} onDecision={(decision) => void review(decision)} />}
          {run.decision && <section className="section">
            <h2>Decision</h2>
            <p>{({ approved: "Approved", edited: "Edited", rejected: "Rejected" })[run.decision.decision]}</p>
            {run.decision.decision === "rejected" && run.decision.reason && <p>{run.decision.reason}</p>}
            {run.final_patch && <pre>{run.final_patch}</pre>}
          </section>}
          {(run.findings.length > 0 || (run.proposal?.findings.length ?? 0) > 0) &&
            <section className="section"><h2>Findings</h2><ul className="findings">
              {run.findings.map((item, i) => <li key={i}><strong>{item.evidence}</strong>
                <span className="mono">{item.path}:{item.line} · {item.code}</span></li>)}
              {run.proposal?.findings.map((item, i) => <li key={`context-${i}`}>
                <strong>{item.title}</strong><span>{item.rationale}</span></li>)}
            </ul></section>}
          {run.sandbox.length > 0 && <section className="section">
            <h2>PostgreSQL sandbox</h2><ol className="findings sandbox">
              {run.sandbox.map((item, i) => <li key={i}><strong>{item.status}
                {item.sqlstate && ` · SQLSTATE ${item.sqlstate}`}</strong>
                <span>{item.autocommit ? "Autocommit" : "Transaction"}
                  {item.locks.length > 0 && ` · ${item.locks.join(", ")}`}
                  {item.plan_nodes.length > 0 && ` · ${item.plan_nodes.join(" → ")}`}</span>
              </li>)}
            </ol>
          </section>}
          {run.usage && <section className="section">
            <h2>Model usage</h2>
            <p className="mono">{run.usage.model} · {run.usage.input_tokens ?? "—"} input tokens ·
              {" "}{run.usage.output_tokens ?? "—"} output tokens
              {run.usage.cost_usd !== null && ` · USD ${run.usage.cost_usd}`}</p>
          </section>}
          <details className="section"><summary>Langfuse trace</summary>
            <p className="mono trace-id">{run.trace_id}</p>
          </details>
          <details className="section"><summary>Original diff</summary><pre>{run.diff}</pre></details>
        </article>}
      </main>
    </div>
  </>;
}
