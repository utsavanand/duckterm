import { authHeaders } from "./api";

// The /api/autopilot routes (src/duckterm/autopilot/api.py), behind the
// `autopilot` development flag.

export type TriggerType = "github-issue" | "github-pr" | "github-ci" | "jira-issue" | "slack-message" | "schedule";
// github-issue: labels to watch (none means every issue); github-ci: the branch.
export type TriggerSettings = { labels?: string[]; branch?: string };

export interface AutopilotFlow {
  id: string;
  kit: string;
  name: string;
  description: string;
  triggers: TriggerType[];
  gated: boolean;
  source?: "bundled" | "added";
  // an added MetaHarness: still the version the owner reviewed
  reviewed?: boolean;
}

export interface AutopilotEntry {
  id: string;
  on: boolean;
  created_at: number;
  flow: string;
  name: string;
  workspace: string;
  repo: string;
  issue_repo?: string;
  triggers: Partial<Record<TriggerType, TriggerSettings>>;
  approvals: { spec_on_visible: boolean };
  budget_m: number;
  max_runs: number;
  test_command?: string;
  auto_merge?: AutoMerge;
  // changed files matching these globs always ask before merging
  paths?: string[];
  // autopilots saved before the one path box had three (security, data, AI)
  rules?: Record<string, string[]>;
  merge_by?: MergeBy;
  merge_agent?: { key: string; name: string };
  active: number;
  watch: { checked_at?: number; error?: string };
}

export interface AutopilotRun {
  id: string;
  autopilot: string;
  autopilot_name: string;
  workspace: string;
  flow: string;
  repo: string;
  trigger: TriggerType;
  item: { number?: number | null; title?: string; url?: string; started_by?: string | null; sha?: string };
  // a CI fix's branch: where it starts and its pull request goes; "" for the default branch
  base?: string;
  branch: string;
  state: "starting" | "running" | "waiting_gate" | "succeeded" | "merged" | "ended" | "rejected" | "needs_info" | "declined" | "failed" | "cancelled" | "interrupted";
  // After the pull request opens: waiting for CI, fixing it, at the merge gate, merging.
  stage?: "ci" | "fixing-ci" | "merge-gate" | "merging" | "handoff" | null;
  // when each delivery stage began (and the pull request opened, merged)
  stages?: { stage: string; at: number }[];
  // every step the run is set to take: its flow's, then the server's delivery stages
  plan?: string[];
  // the run's token budget, in millions, copied from its autopilot when it started
  budget_m?: number;
  sandbox?: string;
  // each sandbox the run had: a new one starts after every gate
  sandboxes?: { name: string; runtime: string; started_at: number; ended_at?: number }[];
  // what the run posted on the issue, in order
  activity?: { kind: string; at: number; text: string }[];
  // set when the pull request was handed to an agent to merge
  handoff?: { key: string; name: string; asked_at: number; sent_at?: number };
  ci?: "pass" | "fail" | "timeout" | "none";
  ci_head?: string;
  // each check on ci_head as last read: GitHub's conclusion, or its status while running
  ci_checks?: { name: string; state: string; url: string }[];
  ci_fixes?: number;
  merged_sha?: string;
  cancel_reason?: string;
  rerun_from?: string;
  // status comments posted on the issue: kind -> comment id
  comments?: Record<string, number>;
  issue_repo?: string;
  merge_reasons?: string[];
  path_hits?: { field: string; path: string }[];
  spec_class?: Classification | null;
  diff_class?: Classification | null;
  // Why a run ended at triage (needs_info, declined).
  outcome?: string;
  started_at: number;
  ended_at?: number;
  tokens?: number;
  error?: string;
  failure?: unknown;
  current?: string;
  steps?: { step: string; attempt: number; exit?: number | null; choice?: string | null }[];
  pushed?: boolean;
  pr?: { number: number; url: string; base: string };
  pr_error?: string;
  pr_skipped?: string;
  // Set while state is waiting_gate. `shown` is the step output the gate
  // asks about (the spec), as text written by the model; `why` is the policy
  // step's reason for asking.
  gate?: {
    step: string; question: string; choices: string[]; shown: string; shown_sha256?: string; why: string; asked_at: number;
    // merge gates: the commit to merge; shadow is set on gates from before 2026-11-30
    head?: string; shadow?: boolean;
  } | null;
  answers?: { step: string; answer: string; note?: string | null; by: string; at: number }[];
  // What the spec step judged the fix to touch; the policy reads it.
  classification?: Classification | null;
}

// What one step attempt did, read from its harness's event stream.
export interface AutopilotTranscript {
  kept: boolean;
  cut?: boolean;
  events: { kind: "message" | "tool" | "result"; name: string; text: string; error: boolean }[];
}

export interface Classification {
  surfaces?: string[];
  user_visible?: boolean;
  regression?: { level?: string; features?: string[] };
  security?: { level?: string; areas?: string[] };
  ai?: string;
  data?: string;
  size?: string;
}

// One step attempt from the kit runner's receipt. Times are Unix seconds.
export interface AutopilotAttempt {
  step: string;
  attempt: number;
  kind: string | null;
  status: string | null;
  exit: number | null;
  choice: string | null;
  reason: string | null;
  harness?: string | null;
  started_at: number | null;
  finished_at: number | null;
}

export interface AutopilotGate {
  step: string;
  question: string | null;
  choices: string[];
  asked_at: number;
  response: { choice?: string } | null;
}

export interface AutopilotChanges {
  files: { path: string; added: number; removed: number; binary: boolean }[];
  patch: string;
  cut: boolean;
}

export interface AutopilotRunDetail extends AutopilotRun {
  // steps of the run's own flow it reached, which Rerun can start from
  rerun_steps?: string[];
  attempts: AutopilotAttempt[];
  gates: AutopilotGate[];
  loops: Record<string, number>;
  issue_body: string;
  // a CI fix: the failed checks' log that started it
  ci_log?: string;
  spec: string | null;
  // where the spec file sits in the repository
  spec_path?: string | null;
  changes: AutopilotChanges | null;
  // the latest model calls, saved from the model proxy when each sandbox stops
  calls?: ModelCall[];
  calls_total?: number;
  sandbox_spec?: { image: string; cpus: string; memory: string; pids: number };
  // the run's clone on this Mac, for Open in a terminal
  clone_path?: string | null;
}

// One call through the model proxy. `ts` is Unix seconds; a refused call has
// `why` and no usage.
export interface ModelCall {
  ts: number;
  path?: string;
  model?: string | null;
  status?: number | null;
  allowed: boolean;
  why?: string;
  input?: number;
  output?: number;
  cache_read?: number;
  cache_write?: number;
  charged?: number;
}

export interface AutopilotSummary {
  available: boolean;
  active: number;
  waiting_gate: number;
  done_today: number;
  merged_today: number;
  failed_today: number;
  tokens_today: number;
}

export interface AutopilotOverview {
  flows: AutopilotFlow[];
  triggers: Record<TriggerType, { needs: string | null; available: boolean }>;
  autopilots: AutopilotEntry[];
  runs: AutopilotRun[];
  summary: AutopilotSummary;
  problems: string[];
  // what a new autopilot's path-rules box starts with
  defaults?: { path_rules: string[] };
}

export interface AutopilotDraft {
  flow: string;
  name: string;
  workspace: string;
  repo: string;
  // "" when issues come from repo itself
  issue_repo: string;
  triggers: Partial<Record<TriggerType, TriggerSettings>>;
  approvals: { spec_on_visible: boolean };
  budget_m: number;
  max_runs: number;
  test_command: string;
  auto_merge: AutoMerge;
  paths: string[];
  merge_by: MergeBy;
  merge_agent?: { key: string; name: string };
}

// "off": you approve every merge; "on": a low-risk one merges when CI passes.
// Turning it on takes Touch ID.
export type AutoMerge = "off" | "on";
// Who merges once CI passes: the autopilot (at its merge gate), you on GitHub, or an agent.
export type MergeBy = "autopilot" | "owner" | "agent";

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    cache: "no-store",
    headers: authHeaders(body === undefined ? undefined : { "Content-Type": "application/json" }),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data: unknown = await res.json().catch(() => ({}));
  if (!res.ok) {
    const error = (data as { error?: unknown }).error;
    throw new Error(typeof error === "string" && error ? error : `${res.status} ${res.statusText}`);
  }
  return data as T;
}

export type HandRun = {
  run_id: string;
  flow: string;
  state: "running" | "succeeded" | "failed" | "waiting_gate" | string;
  started_at: number;
  current?: { step?: string } | null;
  steps_done: number;
  inputs: Record<string, unknown>;
  agent: string;
  workspace?: string;
};

export type WorkspaceFlowsData = {
  repos: string[];
  automations: AutopilotFlow[];
  // Why each enabled MetaHarness that lists no automations failed to load.
  kit_errors: Record<string, string>;
  commands: string[];
  hand_runs: HandRun[];
};

export const autopilotApi = {
  // A workspace includes its subfolders.
  overview: (workspace?: string) =>
    call<AutopilotOverview>("GET", workspace === undefined ? "/api/autopilot" : `/api/autopilot?workspace=${encodeURIComponent(workspace)}`),
  // One workspace's repositories, the automations and /commands its
  // MetaHarnesses offer, and the flows its agents started by hand.
  workspace: (name: string) =>
    call<WorkspaceFlowsData>("GET", `/api/autopilot/workspace?name=${encodeURIComponent(name)}`),
  // Hand-started flows still going, in every workspace.
  handRuns: () => call<HandRun[]>("GET", "/api/autopilot/hand-runs"),
  summary: () => call<AutopilotSummary>("GET", "/api/autopilot/summary"),
  repositories: () => call<string[]>("GET", "/api/autopilot/repositories"),
  create: (draft: AutopilotDraft) => call<AutopilotEntry>("POST", "/api/autopilot/autopilots", draft),
  // backlog: what happens to open issues an edit's new labels match ("new" by default).
  update: (id: string, patch: Partial<AutopilotDraft> & { on?: boolean; backlog?: "run" | "new" }) =>
    call<AutopilotEntry>("PATCH", `/api/autopilot/autopilots/${encodeURIComponent(id)}`, patch),
  // Open issues an edit's labels and issue repository would match that have not run.
  backlog: (id: string, patch: Partial<AutopilotDraft>) =>
    call<{ issues: number[] }>("POST", `/api/autopilot/autopilots/${encodeURIComponent(id)}/backlog`, patch),
  // Test commands the repository's own CI and project files run.
  checkRepo: (repo: string) =>
    call<{ candidates: { command: string; source: string }[]; note: string }>("POST", "/api/autopilot/check-repo", { repo }),
  remove: (id: string) => call<{ ok: boolean }>("DELETE", `/api/autopilot/autopilots/${encodeURIComponent(id)}`),
  run: (id: string) => call<AutopilotRunDetail>("GET", `/api/autopilot/runs/${encodeURIComponent(id)}`),
  // issue is left out for a CI autopilot: it fixes its branch's newest failed commit
  runOnce: (id: string, issue?: number) =>
    call<{ run_id: string }>("POST", `/api/autopilot/autopilots/${encodeURIComponent(id)}/run`, { issue }),
  cancel: (runId: string) => call<{ ok: boolean }>("POST", `/api/autopilot/runs/${encodeURIComponent(runId)}/cancel`, {}),
  // Run an ended run again from one of its steps; steps before it keep their outputs.
  rerun: (runId: string, step: string) =>
    call<{ ok: boolean }>("POST", `/api/autopilot/runs/${encodeURIComponent(runId)}/rerun`, { step }),
  transcript: (runId: string, step: string, attempt: number) =>
    call<AutopilotTranscript>("POST", `/api/autopilot/runs/${encodeURIComponent(runId)}/transcript`, { step, attempt }),
  // Touch ID: the Mac app signs the server's challenge for this merge.
  mergeChallenge: (runId: string) =>
    call<{ payload: string }>("POST", `/api/autopilot/runs/${encodeURIComponent(runId)}/merge/challenge`, {}),
  mergeApprove: (runId: string, payload: string, signature: string) =>
    call<{ ok: boolean }>("POST", `/api/autopilot/runs/${encodeURIComponent(runId)}/merge/approve`, { payload, signature }),
  // Turning auto-merge on: the Mac app signs a challenge bound to this autopilot's setup.
  autoMergeChallenge: (id: string) =>
    call<{ payload: string }>("POST", `/api/autopilot/autopilots/${encodeURIComponent(id)}/auto-merge/challenge`, {}),
  autoMergeApprove: (id: string, payload: string, signature: string) =>
    call<AutopilotEntry>("POST", `/api/autopilot/autopilots/${encodeURIComponent(id)}/auto-merge/approve`, { payload, signature }),
  // shown_sha256: the gate's, as read, so an answer cannot apply to a spec rewritten since
  answer: (runId: string, step: string, answer: string, note?: string, shown_sha256?: string) =>
    call<{ ok: boolean }>("POST", `/api/autopilot/runs/${encodeURIComponent(runId)}/gate`, { step, answer, note, shown_sha256 }),
};
