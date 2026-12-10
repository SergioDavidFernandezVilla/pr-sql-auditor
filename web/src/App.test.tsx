// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { decide, getRun, listRuns } from "./api";
import type { Decision, Run } from "./api";

vi.mock("./api", () => ({ listRuns: vi.fn(), getRun: vi.fn(), decide: vi.fn(), startRun: vi.fn() }));
let eventSource: EventTarget;
class Events extends EventTarget {
  close = vi.fn();
  constructor() { super(); eventSource = this; }
}

const reviewing: Run = {
  thread_id: "demo-test-id", run_id: "run", config_profile: "cheap_tools", status: "interrupted",
  trace_id: "trace-test-id",
  diff: "diff --git a/a b/a", revision: "ready",
  proposal: { summary: "Index review", patch: "patch", findings: [] },
  findings: [], sandbox: [{ status: "ok", autocommit: true, sqlstate: null,
    locks: ["ShareLock"], plan_nodes: ["Seq Scan"] }],
  usage: null, decision: null, final_patch: null, error: null,
};

beforeEach(() => {
  vi.stubGlobal("EventSource", Events);
  vi.mocked(listRuns).mockResolvedValue([reviewing]);
  vi.mocked(getRun).mockResolvedValue({ ...reviewing, status: "running", proposal: null, sandbox: [] });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals(); });

async function openReview() {
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: /demo-tes/ }));
  await screen.findByRole("status", { name: "" });
  vi.mocked(getRun).mockResolvedValue(reviewing);
  eventSource.dispatchEvent(new Event("status"));
  await screen.findByRole("heading", { name: "Human review" });
}

describe("audit review", () => {
  it.each([
    ["Approve proposal", { decision: "approved" }, "Approved"],
    ["Edit", { decision: "edited", text: "reviewed patch" }, "Edited"],
    ["Reject", { decision: "rejected", reason: "" }, "Rejected"],
  ] as const)("%s after an SSE update", async (button, decision, label) => {
    vi.mocked(decide).mockResolvedValue({ ...reviewing, status: "completed", decision: decision as Decision });
    await openReview();
    expect(screen.getByText(/ShareLock/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: button }));
    if (button === "Edit") {
      fireEvent.change(screen.getByLabelText("Edited proposal"), { target: { value: "reviewed patch" } });
      fireEvent.click(screen.getByRole("button", { name: "Save edits" }));
    }
    if (button === "Reject") fireEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));
    await waitFor(() => expect(decide).toHaveBeenCalledWith(reviewing.thread_id, decision));
    expect(await screen.findByText(label)).toBeTruthy();
  });
});
