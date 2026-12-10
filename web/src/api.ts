export type Profile = "baseline" | "cheap_tools" | "hybrid_cached";
export type Status = "running" | "interrupted" | "completed" | "failed";
export type Decision =
  | { decision: "approved" }
  | { decision: "edited"; text: string }
  | { decision: "rejected"; reason?: string };

export interface RunSummary {
  thread_id: string;
  run_id: string;
  config_profile: Profile;
  status: Status;
}

export interface Run extends RunSummary {
  diff: string;
  trace_id: string;
  findings: { code: string; severity: string; path: string; line: number; evidence: string }[];
  proposal: { summary: string; patch: string; findings: { title: string; severity: string; rationale: string }[] } | null;
  sandbox: { status: string; autocommit: boolean; sqlstate: string | null; locks: string[]; plan_nodes: string[] }[];
  usage: { model: string; attempts: number; input_tokens: number | null; output_tokens: number | null; cost_usd: number | null } | null;
  decision: Decision | null;
  final_patch: string | null;
  error: string | null;
  revision: string;
}

async function request<T>(path = "", body?: unknown): Promise<T> {
  const response = await fetch(`/api/runs${path}`, body === undefined ? undefined : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error: { detail?: unknown } = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export const listRuns = () => request<RunSummary[]>();
export const getRun = (id: string) => request<Run>(`/${id}`);
export const startRun = (diff: string, config_profile: Profile) =>
  request<{ thread_id: string; events_url: string }>("", { diff, config_profile });
export const decide = (id: string, decision: Decision) => request<Run>(`/${id}/decision`, decision);
