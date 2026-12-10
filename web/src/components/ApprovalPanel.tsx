import { useState } from "react";
import type { Decision, Run } from "../api";

export default function ApprovalPanel({
  run, pending, onDecision,
}: {
  run: Run;
  pending: boolean;
  onDecision: (decision: Decision) => void;
}) {
  const [mode, setMode] = useState<"edit" | "reject" | null>(null);
  const [text, setText] = useState(run.proposal?.patch ?? "");
  const [reason, setReason] = useState("");

  return <section className="review" aria-labelledby="review-title">
    <h2 id="review-title">Human review</h2>
    <div className="actions">
      <button disabled={pending} onClick={() => onDecision({ decision: "approved" })}>
        {pending ? "Submitting…" : "Approve proposal"}
      </button>
      <button className="secondary" disabled={pending} aria-pressed={mode === "edit"}
        onClick={() => setMode(mode === "edit" ? null : "edit")}>Edit</button>
      <button className="secondary danger" disabled={pending} aria-pressed={mode === "reject"}
        onClick={() => setMode(mode === "reject" ? null : "reject")}>Reject</button>
    </div>
    {mode === "edit" && <form className="decision-form" onSubmit={(event) => {
      event.preventDefault();
      onDecision({ decision: "edited", text });
    }}>
      <label htmlFor="edited">Edited proposal</label>
      <textarea id="edited" value={text} onChange={(event) => setText(event.target.value)}
        maxLength={30000} rows={7} required disabled={pending} />
      <button disabled={pending || !text.trim()}>Save edits</button>
    </form>}
    {mode === "reject" && <form className="decision-form" onSubmit={(event) => {
      event.preventDefault();
      onDecision({ decision: "rejected", reason });
    }}>
      <label htmlFor="reason">Reason for rejection (optional)</label>
      <textarea id="reason" value={reason} onChange={(event) => setReason(event.target.value)}
        maxLength={2000} rows={3} disabled={pending} />
      <button className="secondary danger" disabled={pending}>Confirm rejection</button>
    </form>}
  </section>;
}
