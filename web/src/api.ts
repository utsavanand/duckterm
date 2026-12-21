import type { ChatTiming } from "./ChatProgress";
import { desktop, destinationRequest } from "./desktop";
import type { CheckpointClock } from "./CheckpointAge";
import type { AgentMergeService, AgentMergePreview, AgentMergeRecord, MergeTarget } from "./AgentMergeDialog";
import type { OpenCodeLaunchOptions } from "./OpenCodeOptions";
import type { ConversationRecoveryService, ConversationIdentity, ConversationCandidates } from "./conversationRecoveryState";
import type { ForkMergePreview, ForkMergeRecord, ForkMergeService } from "./ForkMergeDialog";
import { routedFetch as fetch, sessionFetch, splitSessionRef, setRemoteGroup, changeRemoteFolders } from "./hostTransport";
// Thin wrapper over the Duckterm server. Every POST action the backend
// exposes lives here so components never hand-roll fetches.

// The per-install secret, injected into index.html by the server. Sent on every
// state-changing request so the server can tell the real dashboard from a
// cross-origin forgery. Read once at module load.
const TOKEN =
  document
    .querySelector('meta[name="duckterm-token"]')
    ?.getAttribute("content") ?? "";

export function authHeaders(extra?: Record<string, string>): HeadersInit {
  return { "X-Duckterm-Token": TOKEN, ...extra };
}

// The backend owns the feature lists. This describes the local server, not a license.
export interface EditionDescription {
  display_name?: string; // Older servers omit this additive display-only field.
  id: "lite" | "code" | "full";
  features: string[];
}

async function sharedFolder(action: "create" | "move" | "delete", old: string, next: string) {
  if (!desktop()?.canCollaborate) return null;
  const result = await destinationRequest<{ handled: boolean; pending: boolean }>("local", "collaboration-folder", { action, old, new: next });
  if (!result.handled) return null;
  window.dispatchEvent(new Event("remote-sessions-refresh"));
  return { pending: result.pending, created: next, moved: old, to: next, deleted: old };
}

// Oracle's optional local neural voice (Kokoro), from GET /voice/status.
export type LocalVoiceStatus =
  | { state: "unsupported"; reason: string }
  | { state: "absent"; size: string }
  | { state: "installing"; step: string; done: number; size: string }
  | { state: "ready"; voices: { id: string; label: string; accent: string }[] }
  | { state: "failed"; reason: string; size: string };

// One Ask Oracle exchange, as stored server-side (at = epoch ms).
// GET /checkpoint-health: agents active in the last 7 days, problems first.
export interface AgentMemoryHealth {
  key: string; name: string; runtime: string | null;
  status: "failing" | "none" | "behind" | "current";
  saved_at: number | null; new_messages: number; gaps: number; active_at: number;
  last_attempt: { at: number; state: string | null; reason: string | null } | null;
}
export interface CheckpointHealth { automatic: boolean | null; agents: AgentMemoryHealth[] }

export interface CheckpointSettings {
  lookback_records: number | "all";
  writer_model: "haiku" | "sonnet" | "opus";
  automatic: boolean;
  // Server-written [off, on] times; on is null while still off.
  automatic_off?: [number, number | null][];
}

export type AiProvider = "anthropic" | "openai" | "openrouter" | "custom";

export interface AiSettings {
  backend: "harness" | "api" | "duckterm";
  harness: "auto" | "claude-code" | "codex";
  provider: AiProvider;
  base_url: string;
  fast_model: string;
  deep_model: string;
  harness_fast_model: "haiku" | "sonnet" | "opus";
  harness_deep_model: "haiku" | "sonnet" | "opus";
}

// GET /ai-settings. keys never carry the key itself, only whether one is set.
export interface AiState {
  settings: AiSettings;
  keys: Record<AiProvider, { saved: boolean; source: "env" | "stored" | "" }>;
  harness: "claude-code" | "codex" | null;
  models: { fast: string; deep: string };
}

export interface CheckpointPlan {
  available_records: number;
  processed_records: number;
  pending_records: number;
  default_records: number | "all";
  selected_records: number;
  remaining_records: number;
  order: "oldest_unprocessed_first" | "newest_unprocessed_first";
  selection_plan: Record<string, unknown>;
}
// Remote hosts on older versions still send batch_records and a numeric default.
export function validCheckpointPlan(value: CheckpointPlan) {
  const counts = [value.available_records, value.processed_records, value.pending_records, value.selected_records, value.remaining_records];
  const fallback = value.default_records === "all" ? value.pending_records : value.default_records;
  return counts.every(n => Number.isSafeInteger(n) && n >= 0)
    && (value.default_records === "all" || (Number.isSafeInteger(value.default_records) && value.default_records >= 1 && value.default_records <= 1000))
    && value.available_records === value.processed_records + value.pending_records
    && value.selected_records === Math.min(fallback, value.pending_records)
    && value.remaining_records === value.pending_records - value.selected_records
    && ["oldest_unprocessed_first", "newest_unprocessed_first"].includes(value.order);
}
export interface CheckpointSelection {
  plan: CheckpointPlan["selection_plan"];
  records: number | "all";
}

export interface ModelChoice { id: string; label: string; }

export interface RestartStatus {
  id?: string;
  memory?: { version: number };
  process_state?: "source_running" | "source_stopped" | "target_running" | "unknown";
  status?: "queued" | "restarting" | "completed" | "failed" | "canceled";
  can_restart?: boolean;
  draft_clear?: boolean;
  after_turn?: boolean;
  model?: string;
  requested_model?: string;
  requested_harness?: string;
  interrupt?: boolean;
  source_harness?: string;
  context?: "native" | "seeded_new_conversation";
  configured_model?: string;
  cli_version?: string;
  previous_cli_version?: string;
  reason?: string;
  error?: string;
}

export interface RestartOptions {
  memory_switch?: { version: number; available: boolean; reason?: string };
  supports_interrupt_switch?: boolean;
  current: { harness: string; model: string; conversation_generation?: string };
  resume_restart: { available: boolean; reason?: string };
  harnesses: { name: string; available: boolean; reason?: string; models: ModelChoice[]; model_selection: { available: boolean; reason?: string }; model_reason?: string; context: "native" | "seeded_new_conversation" }[];
  draft_clear?: boolean; after_turn?: boolean; reason?: string;
}

export interface OracleExchange {
  progress?: ChatTiming;
  q: string;
  a: string;
  at: number;
  // A message sent to one session: its inbox id, its name, and its reply so far.
  key?: string;
  to?: string;
  reply?: { status: InboxMessage["status"]; answer: string | null; answered_at: number | null };
  dispatch?: {
    assigned?: boolean;
    request_key: string;
    target: { kind: "session" | "folder"; id: string };
    label: string;
    recipients: { session_id: string; name: string; message_id: string; status: InboxMessage["status"]; answer: string | null; answered_at?: number | null }[];
  };
}

// A plain-language folder message the owner must confirm before it is sent.
export interface FolderMessagePlan {
  identity: string;
  target: { kind: "session" | "folder"; id: string };
  label: string;
  text: string;
  recipients: { session_id: string; name: string }[];
}

// Agent-to-agent mail: who wrote to whom, never the text.
export interface PeerMail {
  id: string;
  sender: string;
  recipient: string;
  kind: string;
  created_at: number;
}

// One Fleet monitor Pulse item from GET /fleet/pulse (needs-you items come from relay notes).
export interface PulseEvent { kind: "needs" | "pr" | "release" | "artifact" | "idle_stop"; notice_id?: string; can_resume?: boolean; at: number; title: string; name?: string; session_key?: string; repo?: string; detail?: string; count?: number }

export interface FleetAnswer { answer: string; exchange: OracleExchange; sessions: string[] }

// Ask Oracle reading a message as a send to one agent (flag oracle_messages).
export interface OracleAgent { id: string; name: string; folder: string }
// An Ask DuckTerm action (flag ask_intents) the owner confirms. Approve only
// opens the Approve screen; the merge itself needs Touch ID.
export type OracleAction =
  | { kind: "answer"; agent: OracleAgent; doing: string; note: { id: string; question: string }; text: string }
  | { kind: "checkpoint" | "stop" | "restart"; agent: OracleAgent; doing: string }
  | { kind: "approve"; pr: { repo: string; number: number; title: string; label: string; head_sha?: string } };
export type OracleRouted =
  | FleetAnswer
  // records: what DuckTerm's records already say, when the text asks a question.
  | { plan: OracleAgent & { text: string; records?: string } }
  | { clarify: { text: string; candidates: OracleAgent[] } }
  | { action: OracleAction };

export interface FolderRecipients {
  identity: string;
  sessions: BroadcastTarget[];
  folders: { path: string; name: string; recipients: BroadcastTarget[] }[];
}

// Delegation: Oracle project-manages one workspace for the owner.
export interface DelegationHoldup {
  work: string;
  holding: string;
  agent: string;
  text: string; // the message sent, or what the owner must decide
  did: "messaged" | "decided" | "asked_owner" | "left";
  why?: string; // left: why no message went
}
export type DelegationPermission = "choices" | "disputes" | "commands" | "checks" | "pushes";
// Something an agent asked the owner that Oracle answered under the delegation.
export interface DelegationDecision { at: number; agent: string; session_key: string; asked: string; answer: string; why: string }
// Something Oracle read and left open for the owner, with its reason.
export interface DelegationLeft { delegation: string; agent: string; session_key: string; asked: string; why: string }
export interface Delegation {
  id: string;
  folder: string;
  goal: string;
  allow?: DelegationPermission[];
  // Where a push Oracle approves may go: the workspace's origins when it was given.
  origins?: string[];
  decisions?: DelegationDecision[];
  status: "active" | "taken";
  created_at: number;
  expires_at: number;
  reviews: { at: number; agents: number; summary: string; holdups: DelegationHoldup[]; error?: string }[];
}
export interface DelegationState { delegations: Delegation[]; left?: DelegationLeft[]; reviewing: string[]; folders: string[]; review_minutes: number }

// Oracle Relay: a note for something a session needs from the owner.
export interface RelayNote {
  id: string;
  session_key: string;
  name: string;
  folder: string;
  runtime: string;
  kind: "approval" | "choice" | "question";
  status: "open" | "answered" | "handled" | "ended";
  created_at: number;
  closed_at?: number;
  moved_on?: boolean; // question: closed because the agent carried on without an answer
  question?: string; // choice: the agent's question; question: the classifier's one-line ask
  options?: string[];
  questions?: { question: string; options: string[] }[]; // choice: every question in the menu form
  urgency?: "blocked" | "approval" | "offer";
  excerpt?: string; // question notes: the end of the agent's final message
  detected_without_model?: boolean;
  tool?: string;
  detail?: string;
  blocking?: boolean;
  answer?: string;
  answered_by?: string; // "owner", a rule id like "R2", or "delegation D1"
  decided?: string; // answered under a delegation: Oracle's answer, without the wrapper the agent saw
  why?: string; // answered under a delegation: Oracle's reason
  route?: "approval" | "keystroke" | "prompt" | "prompt-stuck" | "inbox";
  route_reason?: string | null;
  suggestion?: { rule_id: string; reply: string };
}

export interface RelayRule {
  id?: string;
  kind: "approval" | "answer";
  summary?: string;
  tool?: string | null;
  command_pattern?: string | null;
  folder?: string | null;
  action?: "approve" | "deny";
  keywords?: string[];
  reply?: string;
  mode?: "draft" | "live";
  streak?: number;
}

export interface RelayState {
  notes: RelayNote[];
  rules: RelayRule[];
  open: number;
}

export interface TokenTotals {
  input: number;
  cache_read: number;
  cache_write: number;
  output: number;
}

// GET /control-tower: the insights the dashboard's session stream lacks.
export interface TowerInsights {
  tokens: { days: number; by_agent: Record<string, TokenTotals> };
  mail: { sent: number; answered: number; nudges: number };
  backup: { destination: "gcs" | "local" | null; status: string | null; finished_at: number | null };
  remote: { available: boolean; count: number };
}

async function post<T>(path: string, body?: unknown, context?: string, progressId?: string): Promise<T> {
  const request = context === undefined ? fetch : (path: string, init?: RequestInit) => sessionFetch(context, path, init);
  const res = await request(path, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json", ...(progressId ? { "X-Duckterm-Chat-Progress": progressId } : {}) }),
    body: JSON.stringify(body ?? {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(
      (data as { error?: string }).error ?? `${res.status} ${res.statusText}`,
    );
  }
  return data as T;
}

// `authed` is for the few reads the server gates on the owner token — reads
// whose body describes the owner rather than the UI's own state.
async function get<T>(
  path: string,
  context?: string,
  { authed = false, signal }: { authed?: boolean; signal?: AbortSignal } = {},
): Promise<T> {
  const init: RequestInit = { cache: "no-store", signal, ...(authed ? { headers: authHeaders() } : {}) };
  const res = await (context === undefined ? fetch(path, init) : sessionFetch(context, path, init));
  if (!res.ok) {
    const data: unknown = await res.json().catch(() => null);
    const detail = data !== null && typeof data === "object" && "error" in data && typeof data.error === "string"
      ? data.error.trim() : "";
    throw new Error(detail || `${res.status} ${res.statusText}`);
  }
  return (await res.json()) as T;
}

export interface LaunchRequest {
  test?: boolean;
  command: string;
  runtime?: "generic" | "claude-code" | "codex";
  repo_path?: string;
  cwd?: string;
  branch?: string;
  base?: string;
  prompt?: string;
  session_key?: string;
  name?: string;
  notes?: string;
  terminal?: string;
  in_terminal?: boolean;
  zsh_theme?: string;
}

export interface Connector {
  managed?: boolean;
  hosted?: boolean;
  name: string;
  title: string;
  description: string;
  identity: string | null;
  sources: string[];
  revoke_url: string;
  credential: string | null; // "gh-cli" | "stored" | null
  installed: Record<string, boolean>; // per harness
  harnesses: string[]; // the agents this connector is registered for
  harnesses_present: Record<string, boolean>; // which agent CLIs exist here
  enabled: boolean; // duckterm_uses && agents_use, for callers that want one answer
  // The two doors. `enabled` cannot say which one is shut, and Disable and a
  // lost harness entry need different fixes, so the panel reads these instead.
  duckterm_uses: boolean; // PR status, repo browser, review, transfers
  agents_use: boolean; // agent sessions can resolve it through their harness
  agents_off_by_choice: boolean; // the owner turned it off, vs an entry went missing
  unreachable_harnesses: string[]; // chosen harnesses with no MCP entry
  runner_ready: boolean; // github-mcp-server or Docker exists here
  ready: boolean;
  detail: string | null;
  last_used: number | null; // epoch ms of the newest hook-reported tool call
  use_count: number;
}

export interface ConnectorCheck {
  name: string;
  ok: boolean;
  tools: number;
  detail: string | null;
}

export interface BrowseEntry {
  name: string;
  path: string;
  is_git: boolean;
  is_kit?: boolean;
}
export interface BrowseKit { file: string; path: string; name?: string; version?: string; description?: string; error?: string }
export interface BrowseResult {
  empty?: boolean;
  path: string;
  parent: string | null;
  is_git: boolean;
  is_kit?: boolean;
  kits?: BrowseKit[];
  entries: BrowseEntry[];
}

export interface InboxMessage {
  id: string;
  sender: string;
  recipient: string;
  recipient_name?: string;
  sender_name: string;
  question: string;
  kind?: "question" | "broadcast";
  sender_kind?: "session" | "owner" | "autopilot";
  requires_reply?: boolean;
  delivery?: { outcome?: string; last_read_at?: number };
  status: "read" | "queued" | "accepted" | "answered" | "declined" | "expired" | "cancelled" | "blocked";
  answer: string | null;
  created_at: number;
  expires_at: number;
  answered_at: number | null;
}

export interface SessionCard {
  session_id: string;
  api_name: string;
  name: string;
  purpose: string;
  activity: string;
  state: string;
  folder: string;
  root: string;
  cwd: string | null;
  next_actions: string[];
  deliverables: string[];
  updated_at: number;
}

export type InboxFilter = "all" | "pending" | "answered";

export interface InboxPage {
  cross_computer_status?: "connected" | "unavailable";
  cross_computer_reason?: string;
  counts?: Record<InboxFilter, number>;
  card?: SessionCard | null;
  messages: InboxMessage[];
  next_cursor: number | string | null;
}

export interface BroadcastTarget {
  session_id: string;
  name: string;
  state: string;
  eligible: boolean;
  reason: string | null;
}
export interface BroadcastResult {
  queued: number;
  skipped: number;
  results: (BroadcastTarget & { status: "queued" | "skipped" })[];
}

export interface BackupState {
  destination: string | null;
  job: {
    id: string;
    status: "running" | "succeeded" | "failed" | "interrupted";
    destination: string;
    started_at: number;
    finished_at: number | null;
    archive_path: string | null;
    result: string | null;
    error: string | null;
  } | null;
}

export type ArtifactKind = "kdd" | "spec" | "research" | "preview" | "evidence" | "report" | "other";
export interface FolderStats { folder: string; updated_at: number; timezone: string; sessions: Record<string, number>; waiting: { key: string; name: string }[]; periods: Record<string, { tokens: number; sent: number; answered: number }>; artifacts: { by_kind: Partial<Record<ArtifactKind, number>>; available: number; removed: number }; }
export interface Artifact {
  kind?: ArtifactKind;
  kind_source?: "inferred" | "declared" | "owner";
  kept?: boolean;
  removed_at?: number | null;
  id: string;
  session_key: string;
  title: string;
  source_path: string;
  media_type: string;
  size: number;
  sha256: string;
  created_at: number;
  updated_at: number;
}
export interface FolderArtifact extends Artifact { session_name: string; session_state: string; folder: string }
export interface ArtifactContent extends Artifact { content_base64: string }

// Pull request rows for the session PRs tab and the folder Pull requests tab
// (docs/pr-review-platform-spec.md §3). Rows come from GET /sessions/:key/prs
// and GET /folders/:path/prs; status is derived server-side.
export type PrStatus = "unpushed" | "pushed" | "draft" | "open" | "changes_requested" | "ci_failing" | "conflict" | "ready" | "merged" | "closed";
export interface PrSummary { number: number; title: string; body: string; url: string; state: "open" | "merged" | "closed"; draft: boolean; author: string; head: string; head_sha: string; base: string; merge_commit_sha: string | null; merged_at: string | null; updated_at: string | null; created_at: string | null }
export interface PrRow {
  repo: string; repo_name: string; github: string | null; branch: string; base: string;
  session: { key: string; name: string } | null; author: string | null; pr: PrSummary | null;
  status: PrStatus; label: string; needs_you: boolean; version: string | null;
  checks: { total: number; failed: number; pending: number; passed: number } | null;
  review: "none" | "approved" | "changes_requested"; conflict: boolean | null; pushed: boolean; unpushed_commits: number;
  ahead: number | null; behind: number | null; size: { files: number; additions: number; deletions: number } | null;
  updated_at: number | null; compare_url: string | null;
  approval?: ApprovalRecord | null;
}
// Touch ID approval = merge and release (docs/specs/pr-widget-approve-delta-spec.md).
export interface ApprovalRecord {
  pr: number; head_sha: string; task_id: string; message_id: string; approved_at: number; fingerprint: string | null;
  release: { key: string; name: string; folder: string };
  task: { status: "in_progress" | "done" | "parked"; note: string; updated_at: number } | null;
}
export interface ApprovalKey { enrolled: boolean; fingerprint: string | null; enrolled_at: number | null; public_key: string | null; path: string; invalid: boolean }
export interface ApprovalState {
  ready: boolean; checks: { name: string; ok: boolean; note: string }[]; flags: { name: string; hits: string[] }[];
  release: { key: string; name: string; folder: string } | null; author: { key: string; name: string; folder: string } | null;
  head_sha: string; key: ApprovalKey; record: ApprovalRecord | null;
}
export interface PrRepo { path: string; name: string; github: string | null; default_branch: string; connected: boolean; error: string | null; fetched_at: number }
export interface PrListResult { rows: PrRow[]; repos: PrRepo[] }

// Review workspace (spec §4 and §9): header and diff for one PR number or branch.
export type Bucket = "high" | "read" | "skim";
export interface DiffLine { kind: " " | "+" | "-" | "\\"; text: string }
export interface DiffHunk { header: string; old_start: number; old_lines: number; new_start: number; new_lines: number; lines: DiffLine[] }
export interface DiffFile {
  path: string; old_path: string | null; status: "added" | "deleted" | "modified" | "renamed" | "copied"; binary: boolean;
  additions: number; deletions: number; hunks: DiffHunk[]; truncated: boolean; total_lines: number;
  bucket: Bucket; bucket_rule: Bucket; rules: { bucket: Bucket; id: string; reason: string }[];
  hash: string; viewed: boolean; stale: boolean; changed_since: boolean | null; whitespace_only: boolean;
}
export interface ReviewDiff { base_sha: string; head_sha: string; since: string | null; whitespace: boolean; files: DiffFile[]; counts: { high: number; read: number; skim: number; viewed: number; changed_since: number } }
export interface ReviewHeader { repo: string; repo_name: string; github: string | null; ref: string; branch: string; base: string; base_sha: string; head_sha: string; commits: number; pr: PrSummary | null; row: PrRow | null; previous_head: string | null; session: { key: string; name: string; progress: string | null } | null }
export type CardStatus = "ready" | "pending" | "omitted" | "failed" | "later" | "stale";
export interface ReviewCard { id: string; number: number; title: string; status: CardStatus; reason?: string; data?: Record<string, unknown>; at?: number; sent?: { session: string; message_id: string; at: number }[] }
export interface ReviewCards { head_sha: string | null; stale: boolean; running: boolean; cards: ReviewCard[] }
export interface Citation { path: string; line: number }
export interface Release { tag: string; at: number; sha: string; subject: string; previous: string | null; merges: { sha: string; subject: string; pr: number | null }[] }
export interface ArchModule { id: string; name: string; lane: "Clients" | "Server" | "Runtime"; files: string[]; what: string }
export interface ArchMap { tag: string; status: "ready" | "pending" | "omitted"; reason?: string; modules?: ArchModule[]; edges?: string[][]; at?: number }
export interface ReleaseCompare { older: string; newer: string; marks: Record<string, "added" | "changed" | "removed" | "unchanged">; removed_modules: ArchModule[]; edges_added: string[][]; edges_removed: string[][]; files_changed: number }
export interface ChatMessage { progress?: ChatTiming; q: string; a: string; citations: Citation[]; hunk: string | null; files: string[]; at: number }
// A fix request sent from the review: to the authoring session's inbox or as a PR comment.
export interface SentRecord { head: string; card: string; row: string | null; to: "inbox" | "github"; session: string | null; message_id: string | null; url: string | null; text: string; at: number }
// A line note for a request-changes review; LEFT is a removed line, numbered in the old file.
export interface ReviewNote { path: string; from: number; to: number; text: string; side?: "LEFT" | "RIGHT" }

async function artifactRequest<T>(path: string, method = "GET"): Promise<T> {
  const response = await fetch(path, { method, cache: "no-store", headers: authHeaders() });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? "Could not load artifacts");
  return result as T;
}


// ── Skill kits (server: duckterm.kits.api) ────────────────────────────────
export interface KitPlanRequest { kit: string; project?: string; harnesses?: string[]; options?: Record<string, string>; fallbacks?: string[] }
export interface KitProcedure {
  name: string; description: string; template: string;
  roles: Record<string, { purpose: string; skills: string[] }>;
  rules: Record<string, unknown>[];
  kit?: string; kit_version?: string | null;
}
export interface KitComponentSummary { name: string; effects?: string; event?: string; match?: string; load?: unknown; invocation?: string; harness?: string; when?: Record<string, string[]>; outputs?: string[] }
export interface KitInventory {
  name: string; version: string; description: string; root: string;
  author?: string | null; license?: string | null;
  options: Record<string, { default?: string; choices?: string[]; description?: string }>;
  components: Record<string, KitComponentSummary[]>;
  component_count: number;
  procedures: KitProcedure[];
  findings: { level: string; component: string; message: string }[];
  valid: boolean;
}
export interface KitPlanRow { component: string; kind: string; harnesses: Record<string, string>; notes: string[] }
export interface KitConflict { path: string; kind: string; detail: string; choices: string[]; component: string }
export interface KitPlan {
  kit: { name: string; version: string }; project: string; harnesses: string[]; options: Record<string, string>;
  findings: { level: string; component: string; message: string }[];
  conflicts: KitConflict[];
  rows: KitPlanRow[];
  files: { path: string; op: string; harness: string; component: string }[];
}
export interface KitReport { kit: string; written: string[]; removed: string[]; kept: string[]; notes: string[] }
export interface KitVerifyReport { kit: string; missing: string[]; drifted: string[] }
export interface KitInstalled {
  name: string; version: string | null; harnesses: string[]; options: Record<string, string>;
  installed_at: number | null; entries: number; trusted: boolean;
  verify: { ok: boolean | null; missing: string[]; drifted: string[] };
  flows: string[]; skills: Record<string, { description: string; effects?: string | null }>; components: string[]; procedures: KitProcedure[];
  details: Record<string, KitDetail[]>;
}
export interface KitDetail { name: string; description?: string; effects?: string; invocation?: string; outputs?: string[]; model?: string; tools?: string[]; load?: string; lines?: number; event?: string; match?: string; blocking?: boolean; timeout?: number; rules?: { tool: string; match: string; decision: string }[]; inputs?: string[]; steps?: { id: string; kind: string }[]; trigger?: string | null; harness?: string; keys?: string[]; form?: string }
export interface KitRunSummary { run_id: string; flow: string; state: string; started_at: number; updated_at?: number; current: { step: string; attempt: number } | null; failure: { step: string; attempt: number; reason: string } | null; inputs?: Record<string, string>; session?: string | null; steps_done?: number; recorded?: boolean }
export interface KitRun extends KitRunSummary {
  harness: string; executor: string;
  attempts: { step: string; attempt: number; kind: string; status: string; choice: string | null; reason: string; outputs: Record<string, unknown> }[];
  gates: { step: string; visit: number; question: string | null; show: unknown; choices: string[]; response: unknown }[];
}
export interface KitTeam { folder: string; team: string; description: string; kit: string; kit_version: string | null; project: string | null; roles: Record<string, { purpose: string; skills: string[] }>; rules: Record<string, unknown>[]; created_at: number; harness?: string | null; sessions?: { role: string; session_key: string }[] }
export interface HarnessPreferences { default_harness: string | null; present: string[]; effective: string | null }
export interface KitsOverview { project: string; kits: KitInstalled[]; procedures: KitProcedure[]; harnesses_present: Record<string, boolean>; runs: KitRunSummary[] }
export interface KitInstall { workspace: string; project: string; version: string | null; harnesses: string[]; installed_at: number | null; trusted: boolean; verify: { ok: boolean | null; missing: string[]; drifted: string[] } }
export interface KitPolicy { scope: "all" | "workspaces"; workspaces?: string[]; options?: Record<string, string>; fallbacks?: string[] }
export interface KitReviewRepository { workspace: string; project: string; installed: boolean; conflicts: KitConflict[]; codex_trusted: boolean | null }
export type KitFix =
  | { kind: "codex-trust"; projects: string[] }
  | { kind: "fallback"; component: string; harnesses: string[] }
  | { kind: "replace"; project: string; path: string };
export interface KitReview { inventory: KitInventory; plan: KitPlan; repositories: KitReviewRepository[]; pending: string[]; fixes: KitFix[] }
export interface KitEnableResult { kit: string; policy: KitPolicy; installed: { workspace: string; project: string }[]; already: { workspace: string; project: string }[]; failed: { workspace: string; project: string; error: string }[]; pending: string[] }
export interface KitEntry {
  name: string; path: string; installed_in: KitInstall[]; error?: string; policy?: KitPolicy | null; pending?: string[]; changed?: boolean;
  version?: string; description?: string; inventory?: KitInventory; details?: Record<string, KitDetail[]>; procedures?: KitProcedure[]; flows?: string[]; automations?: string[]; runs?: KitRunSummary[];
}
export interface KitWorkspace { name: string; repositories: string[] }
export interface KitCatalog { kits: KitEntry[]; workspaces: KitWorkspace[]; harnesses: string[]; harnesses_present: Record<string, boolean> }

const ASK_DROPPED_MS = 50_000;
const ASK_WAIT_MS = 240_000;
const ASK_POLL_MS = 5_000;

export const api = {
  featureFlags: () => get<{ restart_required: boolean; flags: { id: string; name: string; default: boolean; enabled: boolean; reason: string }[] }>("/feature-flags", undefined, { authed: true }),
  edition: () => get<EditionDescription>("/edition", undefined, { authed: true }),
  folderStats: (folder: string) => artifactRequest<FolderStats>(`/folders/${encodeURIComponent(folder)}/stats`),
  sessionPrs: (key: string, refresh = false) => get<PrListResult>(`/sessions/${encodeURIComponent(key)}/prs${refresh ? "?refresh=1" : ""}`, undefined, { authed: true }),
  reviewHeader: (repo: string, ref: string, refresh = false) => get<ReviewHeader>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}${refresh ? "?refresh=1" : ""}`, undefined, { authed: true }),
  reviewDiff: (repo: string, ref: string, options: { whitespace: boolean; since?: string | null }) => {
    const query = new URLSearchParams({ w: options.whitespace ? "1" : "0" });
    if (options.since) query.set("since", options.since);
    return get<ReviewDiff>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/diff?${query}`, undefined, { authed: true });
  },
  releases: (repo: string, ref: string) => get<{ releases: Release[]; maps: Record<string, string>; touched: string[]; shipped: string | null }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/releases`, undefined, { authed: true }),
  archmap: (repo: string, ref: string, tag: string) => get<ArchMap>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/archmap/${encodeURIComponent(tag)}`, undefined, { authed: true }),
  compareReleases: (repo: string, ref: string, older: string, newer: string) => get<ReleaseCompare>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/compare?${new URLSearchParams({ older, newer })}`, undefined, { authed: true }),
  reviewCards: (repo: string, ref: string) => get<ReviewCards>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/cards`, undefined, { authed: true }),
  regenerateCards: (repo: string, ref: string, cards?: string[]) => post<ReviewCards & { started: boolean }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/cards/regenerate`, cards ? { cards } : {}),
  reviewChat: (repo: string, ref: string) => get<{ messages: ChatMessage[]; suggestions: string[]; sent?: SentRecord[] }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/chat`, undefined, { authed: true }),
  reviewAsk: (repo: string, ref: string, body: { question: string; hunk?: string | null }, progressId?: string) => post<ChatMessage>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/ask`, body, undefined, progressId),
  reviewSend: (repo: string, ref: string, body: { card: string; items: string[]; session: string; row?: string }) => post<{ delivered: string; message_id: string; session: string; record?: SentRecord }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/send`, body),
  reviewDraft: (repo: string, ref: string) => post<{ body: string }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/draft-review`),
  approvalState: (repo: string, ref: string) => get<ApprovalState>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/approval`, undefined, { authed: true }),
  approvalChallenge: (repo: string, ref: string) => post<{ payload: string }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/approval/challenge`, {}),
  approvalSubmit: (repo: string, ref: string, body: { payload: string; signature: string }) => post<ApprovalRecord>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/approval/submit`, body),
  approvalKey: () => get<ApprovalKey>("/approval-key", undefined, { authed: true }),
  reviewGithub: (repo: string, ref: string, body: { event: "REQUEST_CHANGES" | "COMMENT"; body: string; notes?: ReviewNote[]; row?: string; card?: string }) => post<{ id: number | null; url: string | null; state: string | null; comments?: number; folded?: number; record?: SentRecord }>(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/github-review`, body),
  markViewed: async (repo: string, ref: string, body: { path: string; hash: string; viewed?: boolean; bucket?: Bucket | "" }) => {
    const res = await fetch(`/review/${encodeURIComponent(repo)}/${encodeURIComponent(ref)}/viewed`, { method: "PUT", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error((data as { error?: string }).error ?? "Could not save viewed state");
    return data as { hash?: string; viewed?: boolean; bucket?: Bucket };
  },
  folderPrs: (folder: string, refresh = false) => get<PrListResult>(`/folders/${encodeURIComponent(folder)}/prs${refresh ? "?refresh=1" : ""}`, undefined, { authed: true }),
  updateArtifact: async (key: string, id: string, patch: { kind?: ArtifactKind; kept?: boolean }): Promise<{ artifact: Artifact }> => {
    const response = await fetch(`/sessions/${encodeURIComponent(key)}/artifacts/${id}`, { method: "PATCH", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(patch) });
    const value = await response.json(); if (!response.ok) throw new Error(value.error || "Could not update artifact"); return value;
  },
  setFocusPin: async (key: string, pinned: boolean): Promise<{ pinned: boolean }> => {
    const res = await fetch(`/sessions/${encodeURIComponent(key)}/focus-pin`, {
      method: "PUT", headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ pinned }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? "Could not save pin");
    return data;
  },
  annotations: (key: string) => get<{ annotations: { id: string; quote: string; note: string; created_at: number }[] }>(`/sessions/${encodeURIComponent(key)}/annotations`, undefined, { authed: true }),
  fileFeedback: async (key: string, file: { path: string; root: string; sha256: string }, quote: string, note: string, page?: number) => {
    const response = await fetch(`/sessions/${encodeURIComponent(key)}/annotations`, {
      method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ file_path: file.path, file_root: file.root, file_sha256: file.sha256, quote, note, pdf_page: page }),
    });
    const data = await response.json();
    if (!response.ok || !data.sent) throw new Error(data.error || "Feedback was not sent. Try again when the agent is live.");
  },
  artifactFeedback: async (key: string, artifact: Artifact, quote: string, note: string, page?: number) => {
    const response = await fetch(`/sessions/${encodeURIComponent(key)}/annotations`, {
      method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ artifact_id: artifact.id, artifact_sha256: artifact.sha256, quote, note, pdf_page: page }),
    });
    const data = await response.json();
    if (!response.ok || !data.sent) throw new Error(data.error || "Feedback was not sent. Try again when the agent is live.");
  },
  artifacts: (key: string) => artifactRequest<{ artifacts: Artifact[] }>(`/sessions/${encodeURIComponent(key)}/artifacts`),
  artifact: (key: string, id: string) => artifactRequest<{ artifact: ArtifactContent }>(`/sessions/${encodeURIComponent(key)}/artifacts/${id}`),
  removeArtifact: (key: string, id: string) => artifactRequest<{ removed: boolean }>(`/sessions/${encodeURIComponent(key)}/artifacts/${id}`, "DELETE"),

  checkpointSettings: () => get<CheckpointSettings>("/checkpoint-settings", undefined, { authed: true }),
  checkpointHealth: () => get<CheckpointHealth>("/checkpoint-health", undefined, { authed: true }),
  saveCheckpointSettings: (value: CheckpointSettings) => post<CheckpointSettings>("/checkpoint-settings", value),
  aiSettings: () => get<AiState>("/ai-settings", undefined, { authed: true }),
  saveAiSettings: (value: AiSettings) => post<AiState>("/ai-settings", value),
  saveAiKey: (provider: AiProvider, key: string, base_url: string) =>
    post<{ provider: AiProvider; saved: true; models: string[] }>("/ai-settings/key", { provider, key, base_url }),
  forgetAiKey: async (provider: AiProvider): Promise<void> => {
    const res = await fetch("/ai-settings/key", {
      method: "DELETE",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ provider }),
    });
    if (!res.ok) throw new Error(((await res.json().catch(() => ({}))) as { error?: string }).error ?? `${res.status} ${res.statusText}`);
  },
  backupStatus: async (): Promise<BackupState> => {
    const res = await fetch("/backup", { cache: "no-store", headers: authHeaders() });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? "Could not load backup status");
    return data;
  },
  startBackup: (destination: string) => post<BackupState>("/backup", { destination }),
  broadcastTargets: async (folder: string): Promise<{ targets: BroadcastTarget[] }> => {
    const res = await fetch(`/folders/${encodeURIComponent(folder)}/broadcast`, { cache: "no-store", headers: authHeaders() });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? "Could not load recipients");
    return data;
  },
  broadcast: (folder: string, text: string, request_key: string) =>
    post<BroadcastResult>(`/folders/${encodeURIComponent(folder)}/broadcast`, { text, request_key }),
  collaborationInstructions: (key: string) => post<{ prompt: string }>(`/sessions/${encodeURIComponent(key)}/collaboration/instructions`),
  introduceCollaboration: (key: string) => post<{ sent: boolean }>(`/sessions/${encodeURIComponent(key)}/collaboration/introduce`),
  inbox: async (key: string, before?: number | string, view: InboxFilter = "all"): Promise<InboxPage> => {
    const query = new URLSearchParams({ view });
    if (before !== undefined) query.set("before", String(before));
    const suffix = `?${query}`;
    const res = await fetch(`/sessions/${encodeURIComponent(key)}/inbox${suffix}`, {
      cache: "no-store",
      headers: authHeaders(),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? "Could not load inbox");
    return data as InboxPage;
  },
  folderInbox: async (folder: string, before?: number | string, view: InboxFilter = "all"): Promise<InboxPage> => {
    const query = new URLSearchParams({ folder, view });
    if (before !== undefined) query.set("before", String(before));
    const res = await fetch(`/folder-interactions?${query}`, { cache: "no-store", headers: authHeaders() });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error ?? "Could not load workspace interactions");
    return data as InboxPage;
  },
  openCodeOptions: () => get<OpenCodeLaunchOptions>("/runtimes/opencode/launch-options"),
  launch: (req: LaunchRequest) =>
    post<{ session_key: string; opened_in_terminal?: boolean }>(
      "/sessions/launch",
      req,
    ),
  browse: (path?: string) =>
    get<BrowseResult>(
      `/browse${path ? `?path=${encodeURIComponent(path)}` : ""}`,
    ),
  branches: (path: string) =>
    get<{ branches: string[] }>(`/branches?path=${encodeURIComponent(path)}`),
  zshThemes: () => get<{ themes: string[] }>("/zsh-themes"),
  connectors: (context?: string, signal?: AbortSignal) => get<{ connectors: Connector[] }>("/connectors", context, { authed: true, signal }),
  enableConnector: (name: string, token?: string, source?: string, context?: string, harnesses?: string[]) =>
    post<Connector>(`/connectors/${name}/enable`, {
      source,
      ...(token ? { token } : {}),
      ...(harnesses ? { harnesses } : {}),
    }, context),
  forgetConnector: (name: string, context?: string) => post<Connector>(`/connectors/${name}/forget`, {}, context),
  disableConnector: (name: string, context?: string) =>
    post<Connector>(`/connectors/${name}/disable`, {}, context),
  verifyConnector: (name: string, context?: string) =>
    post<ConnectorCheck>(`/connectors/${name}/verify`, {}, context),
  folderArtifacts: (folder: string) => artifactRequest<{ artifacts: FolderArtifact[]; truncated?: boolean }>(`/folders/${encodeURIComponent(folder)}/artifacts`),
  folderRecipients: (folder: string) => artifactRequest<FolderRecipients>(`/folders/${encodeURIComponent(folder)}/recipients`),
  folderDispatch: (folder: string, request: { assign?: boolean; identity: string; target: { kind: "session" | "folder"; id: string }; text: string; request_key: string; recipients: string[] }, progressId?: string) =>
    post<{ exchange: OracleExchange }>(`/folders/${encodeURIComponent(folder)}/dispatch`, request, undefined, progressId),
  folderChat: (folder: string) => artifactRequest<{ messages: OracleExchange[] }>(`/folders/${encodeURIComponent(folder)}/chat`),
  // Only a request with a request key can come back as a message plan.
  fleetAsk: (async (question: string, folder?: string, requestKey?: string, signal?: AbortSignal, progressId?: string) => {
    const sent = Date.now();
    try {
      return await post<FleetAnswer | { plan: FolderMessagePlan }>(
        "/fleet/ask",
        { question, ...(folder !== undefined ? { folder } : {}), ...(requestKey !== undefined ? { request_key: requestKey } : {}) }, undefined, progressId,
      );
    } catch (e) {
      // The Mac app's web view drops a request that has had no reply for 60 s
      // ("Load failed"), but a deep answer can take up to the server's 180 s
      // model limit, and the server still saves it to the Oracle chat. So a
      // plain fleet question dropped that late waits for its exchange there;
      // an earlier network failure is the server being down. A routed
      // question (request key) can come back as a plan, which is not saved.
      const dropped = e instanceof TypeError && Date.now() - sent >= ASK_DROPPED_MS;
      if (!dropped || folder !== undefined || requestKey !== undefined) throw e;
      while (Date.now() - sent < ASK_WAIT_MS) {
        await new Promise<void>((resolve, reject) => {
          signal?.throwIfAborted();
          const timer = setTimeout(resolve, ASK_POLL_MS);
          signal?.addEventListener("abort", () => { clearTimeout(timer); reject(signal.reason); }, { once: true });
        });
        const { messages } = await get<{ messages: OracleExchange[] }>("/oracle/chat", undefined, { signal });
        const exchange = messages.find(x => x.q === question && x.at >= sent && !x.key);
        if (exchange) return { answer: exchange.a, exchange, sessions: [] };
      }
      throw e;
    }
  }) as {
    (question: string, folder?: undefined, requestKey?: undefined, signal?: AbortSignal, progressId?: string): Promise<FleetAnswer>;
    (question: string, folder: undefined, requestKey: string, signal?: AbortSignal, progressId?: string): Promise<OracleRouted>;
    (question: string, folder: string, requestKey?: string, signal?: AbortSignal, progressId?: string): Promise<FleetAnswer | { plan: FolderMessagePlan }>;
  },
  oracleChat: () => get<{ messages: OracleExchange[] }>("/oracle/chat"),
  supportAsk: (question: string, progressId?: string) => post<{ exchange: OracleExchange }>("/support/ask", { question }, undefined, progressId),
  chatProgress: (id: string, signal?: AbortSignal) => get<ChatTiming>(`/chat-progress/${id}`, undefined, { authed: true, signal }),
  supportChat: () => get<{ messages: OracleExchange[] }>("/support/chat"),
  clearSupportChat: () =>
    fetch("/support/chat", { method: "DELETE", headers: authHeaders() }).then(
      (r) => r.json() as Promise<{ messages: OracleExchange[] }>,
    ),
  controlTower: () => get<TowerInsights>("/control-tower"),
  fleetPulse: () => get<{ events: PulseEvent[] }>("/fleet/pulse"),
  homePulse: () => get<{ events: PulseEvent[] }>("/home/pulse"),
  fleetMail: () => get<{ messages: PeerMail[] }>("/fleet/mail"),
  relay: (signal?: AbortSignal) => get<RelayState>("/relay", undefined, { signal }),
  voiceStatus: () => get<LocalVoiceStatus>("/voice/status"),
  voiceInstall: async (): Promise<LocalVoiceStatus> => {
    const res = await fetch("/voice/install", { method: "POST", headers: authHeaders() });
    return (await res.json()) as LocalVoiceStatus;
  },
  // A WAV of the line, or an error the caller answers with a macOS voice.
  voiceSay: async (text: string, voice: string): Promise<Blob> => {
    const res = await fetch("/voice/say", {
      method: "POST",
      cache: "no-store",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ text, voice }),
    });
    if (!res.ok) throw new Error(((await res.json().catch(() => ({}))) as { error?: string }).error ?? `HTTP ${res.status}`);
    return res.blob();
  },
  voiceWarm: () => fetch("/voice/warm", { method: "POST", headers: authHeaders() }).then(() => undefined),
  voiceStop: () => fetch("/voice/stop", { method: "POST", headers: authHeaders() }).then(() => undefined),
  voiceRemove: async (): Promise<LocalVoiceStatus> => {
    const res = await fetch("/voice", { method: "DELETE", headers: authHeaders() });
    return (await res.json()) as LocalVoiceStatus;
  },
  relayCount: (signal?: AbortSignal) => get<{ open: number }>("/relay/count", undefined, { signal }),
  relayAnswer: (id: string, answer: string | number) =>
    post<{ note: RelayNote }>(`/relay/${encodeURIComponent(id)}/answer`, { answer }),
  delegations: () => get<DelegationState>("/delegations"),
  giveDelegation: (folder: string, goal: string, hours: number, allow: DelegationPermission[]) => post<{ delegation: Delegation }>("/delegations", { folder, goal, hours, allow }),
  takeDelegation: async (id: string) => {
    const res = await fetch(`/delegations/${encodeURIComponent(id)}`, { method: "DELETE", headers: authHeaders() });
    const data = (await res.json().catch(() => ({}))) as { error?: string };
    if (!res.ok) throw new Error(data.error ?? `${res.status} ${res.statusText}`);
  },
  proposeRule: (text: string, progressId?: string) => post<{ rule: RelayRule }>("/relay/rules/propose", { text }, undefined, progressId),
  createRule: (rule: RelayRule) => post<{ rule: RelayRule }>("/relay/rules", { rule }),
  deleteRule: async (id: string) => {
    const res = await fetch(`/relay/rules/${encodeURIComponent(id)}`, { method: "DELETE", headers: authHeaders() });
    const data = (await res.json().catch(() => ({}))) as { error?: string };
    if (!res.ok) throw new Error(data.error ?? `${res.status} ${res.statusText}`);
  },
  // The owner has looked at this session: lower its raised hand.
  sessionAttended: (key: string) => post<{ attended: boolean }>(`/sessions/${encodeURIComponent(key)}/attended`),
  // oracleChat: the Ask Oracle line that led to this send, saved with it in the chat history.
  messageSession: (key: string, text: string, mode: "inbox" | "prompt", requestKey?: string, oracleChat?: string, progressId?: string) =>
    post<{ delivered: "inbox" | "prompt" | null; exchange?: OracleExchange }>(
      `/sessions/${encodeURIComponent(key)}/message`,
      { text, mode, ...(requestKey !== undefined ? { request_key: requestKey } : {}), ...(oracleChat !== undefined ? { oracle_chat: oracleChat } : {}) }, undefined, progressId,
    ),
  clearOracleChat: () =>
    fetch("/oracle/chat", { method: "DELETE", headers: authHeaders() }).then(
      (r) => r.json() as Promise<{ messages: OracleExchange[] }>,
    ),
  promote: (key: string, opts: { branch?: string; base?: string }) =>
    post<{ worktree: string; branch: string }>(
      `/sessions/${key}/promote`,
      opts,
    ),
  updateSession: (
    key: string,
    meta: { name?: string; notes?: string; group?: string },
  ) =>
    fetch(`/sessions/${key}`, {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(meta),
    }).then((r) => r.json()),
  saveNotes: async (key: string, notes: string, expectedNotes: string) => {
    const response = await fetch(`/sessions/${key}`, {
      method: "PATCH", headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ notes, expected_notes: expectedNotes }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error ?? "Could not save notes");
    return data;
  },
  // Type a follow-up straight to a live agent's stdin (the terminal path,
  // but from the Messages view — no tab switch to answer or steer).
  sendInput: (key: string, text: string) =>
    post<{ written: boolean }>(`/sessions/${key}/input`, { text }),
  submitFollowUp: async (key: string, text: string) => {
    const result = await post<{ written: boolean; submitted?: boolean }>(`/sessions/${key}/input`, { text, submit: true });
    if (!result.submitted) throw new Error("This host did not confirm submission. Check its terminal and update DuckTerm before retrying.");
    return result;
  },
  // Move a session into a folder group; "" ungroups it.
  setGroup: async (key: string, group: string) => {
    if (desktop()?.canCollaborate) {
      const ref = splitSessionRef(key);
      const result = await destinationRequest<{ handled: boolean; updated?: boolean }>(ref.host, "collaboration-move", { key: ref.key, folder: group });
      if (result.handled) { window.dispatchEvent(new Event("remote-sessions-refresh")); return { updated: true }; }
    }
    if (splitSessionRef(key).host !== "local") {
      setRemoteGroup(key, group);
      return Promise.resolve({ updated: true });
    }
    return fetch(`/sessions/${key}`, {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ group }),
    }).then(async (r) => {
      const data = await r.json();
      if (!r.ok) throw new Error(data.error ?? "Could not move session");
      return data as { updated: boolean };
    });
  },
  // Skill kits: the engine behind `duckterm kit`, behind the skill_kits flag.
  // Every call is a POST with the project path in the body.
  kitsCatalog: (context?: string) => post<KitCatalog>("/kits/catalog", {}, context),
  kitsRegister: (kit: string, context?: string) => post<{ name: string; path: string; version: string; description: string }>("/kits/register", { kit }, context),
  kitsUnregister: (name: string, context?: string) => post<{ removed: string }>("/kits/unregister", { name }, context),
  kitsEnable: (body: { kit: string; scope: "all" | "workspaces"; workspaces?: string[]; options?: Record<string, string>; fallbacks?: string[]; replace?: boolean }, context?: string) => post<KitEnableResult>("/kits/enable", body, context),
  kitsReview: (body: { kit: string; scope: "all" | "workspaces"; workspaces?: string[]; options?: Record<string, string>; fallbacks?: string[] }, context?: string) => post<KitReview>("/kits/review", body, context),
  kitsFix: (body: { kind: "codex-trust"; projects: string[] }, context?: string) => post<{ kind: string; trusted: string[] }>("/kits/fix", body, context),
  kitsDisable: (kit: string, context?: string) => post<{ kit: string; policy: null }>("/kits/disable", { kit }, context),
  kitsOverview: (project: string, context?: string) =>
    post<KitsOverview>("/kits/overview", { project }, context),
  kitsPlan: (body: KitPlanRequest, context?: string) =>
    post<{ inventory: KitInventory; plan: KitPlan }>("/kits/plan", body, context),
  kitsInstall: (body: KitPlanRequest & { replace?: boolean }, context?: string) =>
    post<{ plan: KitPlan; report: KitReport }>("/kits/install", body, context),
  kitsUninstall: (project: string, name: string, context?: string) =>
    post<{ report: KitReport }>("/kits/uninstall", { project, name }, context),
  kitsVerify: (project: string, context?: string) =>
    post<{ reports: KitVerifyReport[] }>("/kits/verify", { project }, context),
  kitsRun: (body: { project: string; flow: string; harness?: string; inputs?: Record<string, string> }, context?: string) =>
    post<{ run_id: string; flow: string; harness: string }>("/kits/run", body, context),
  kitsRuns: (project: string, context?: string) =>
    post<{ runs: KitRunSummary[] }>("/kits/runs", { project }, context),
  kitsRunDetail: (project: string, run_id: string, context?: string) =>
    post<{ run: KitRun; steps: { id: string; kind: string; skill?: string | null; question?: string | null; routes?: Record<string, string> | null }[] }>("/kits/run-detail", { project, run_id }, context),
  kitsTeams: (context?: string) => post<{ teams: KitTeam[] }>("/kits/teams", {}, context),
  kitsCreateTeam: (body: { project?: string | null; kit_path?: string; kit: string; team: string; name?: string; sessions?: boolean; harness?: string }, context?: string) =>
    post<{ team: KitTeam; sessions?: { role: string; session_key: string }[]; failed?: { role: string; error: string }[]; harness?: string | null; problem?: string | null }>("/kits/team", body, context),
  harnessPreferences: () => get<HarnessPreferences>("/harness-preferences", undefined, { authed: true }),
  setHarnessPreferences: (default_harness: string | null) => post<HarnessPreferences>("/harness-preferences", { default_harness }),
  kitsGate: (project: string, run_id: string, step: string, answer: string, context?: string) =>
    post<{ run_id: string; resumed: boolean }>("/kits/gate", { project, run_id, step, answer }, context),
  // Legacy skill-kit registry (duckterm-harness.json suites, e.g. uv-suite before its manifest).
  harnesses: (context?: string) =>
    get<{
      harnesses: {
        name: string;
        path: string;
        description?: string;
        compatible?: string[];
        error?: string;
      }[];
    }>("/harnesses", context),
  harnessContents: (name: string, context?: string) =>
    get<{
      compatible: string[];
      contents: { kind: string; name: string; description: string }[];
    }>(`/harnesses/${encodeURIComponent(name)}/contents`, context),
  registerHarness: (path: string, context?: string) =>
    post<{ name: string; description: string; path: string }>(
      "/harnesses/register",
      { path }, context,
    ),
  deregisterHarness: (name: string, context = "") =>
    sessionFetch(context, `/harnesses/${encodeURIComponent(name)}`, {
      method: "DELETE",
      headers: authHeaders(),
    }).then((r) => r.json() as Promise<{ removed: boolean }>),
  // Left-panel folders (persist even when empty).
  folders: () => get<{ folders: string[] }>("/folders"),
  createFolder: async (name: string) =>
    await sharedFolder("create", "", name) ?? post<{ created: string; pending?: boolean }>("/folders", { name }),
  // Re-parent a folder ("" = top level); subfolders + sessions follow.
  moveFolder: async (name: string, parent: string) =>
    await sharedFolder("move", name, [parent, name.split("/").at(-1)].filter(Boolean).join("/")) ?? fetch(`/folders/${encodeURIComponent(name)}`, {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ parent }),
    }).then(async (r) => {
      const d = (await r.json()) as { to?: string; error?: string; pending?: boolean };
      if (!r.ok) throw new Error(d.error ?? `${r.status}`);
      if (!d.pending) changeRemoteFolders(name, d.to!);
      return d as { moved: string; to: string; pending?: boolean };
    }),
  // Rename the leaf (parent unchanged); subfolders + sessions follow.
  renameFolder: async (path: string, name: string) =>
    await sharedFolder("move", path, [...path.split("/").slice(0, -1), name].join("/")) ?? fetch(`/folders/${encodeURIComponent(path)}`, {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ name }),
    }).then(async (r) => {
      const d = (await r.json()) as { to?: string; error?: string; pending?: boolean };
      if (!r.ok) throw new Error(d.error ?? `${r.status}`);
      if (!d.pending) changeRemoteFolders(path, d.to!);
      return d as { moved: string; to: string; pending?: boolean };
    }),
  deleteFolder: async (name: string) =>
    await sharedFolder("delete", name, "") ?? fetch(`/folders/${encodeURIComponent(name)}`, {
      method: "DELETE",
      headers: authHeaders(),
    }).then(async (r) => {
      const result = await r.json();
      if (!r.ok) throw new Error(result.error ?? "Could not delete workspace");
      if (!result.pending) changeRemoteFolders(name, "");
      return result as { deleted: string; pending?: boolean };
    }),
  getSession: (key: string) =>
    get<{ notes?: string | null; name?: string | null }>(`/sessions/${key}`),
  fork: (
    key: string,
    opts: {
      command?: string;
      branch?: string;
      in_terminal?: boolean;
      carry_context?: boolean;
    },
  ) =>
    post<{
      session_key: string;
      branch?: string;
      carried_context?: boolean;
    }>(`/sessions/${key}/fork`, opts),
  forkConversation: (key: string) =>
    post<{
      session_key: string;
      command: string;
      cwd: string;
      carried_conversation?: boolean;
      note?: string | null;
    }>(
      `/sessions/${key}/fork-conversation`,
      { in_terminal: false },
    ),
  models: (key: string) => get<{ models: ModelChoice[] }>(`/sessions/${key}/models`),
  restartStatus: (key: string) => get<RestartStatus>(`/sessions/${key}/restart`),
  restartOptions: (key: string) => get<RestartOptions>(`/sessions/${key}/restart-options`),
  restart: (key: string, model: string, harness?: string, interrupt = false) => post<RestartStatus>(`/sessions/${key}/restart`, { model, ...(harness ? { harness } : {}), ...(interrupt ? { interrupt: true } : {}) }),
  cancelRestart: async (key: string, operationId?: string): Promise<RestartStatus> => {
    const response = await fetch(`/sessions/${key}/restart${operationId ? `?operation_id=${encodeURIComponent(operationId)}` : ""}`, { method: "DELETE", headers: authHeaders() });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error ?? "Could not cancel restart");
    return data;
  },
  idleStop: (key: string) => get<{ enabled: boolean; minutes: number; reason?: string }>(`/sessions/${key}/idle-stop`),
  setIdleStop: (key: string, enabled: boolean) => post<{ enabled: boolean; minutes: number }>(`/sessions/${key}/idle-stop`, { enabled }),
  resumeIdleStop: (key: string, notice_id: string) => post<{ resumed: boolean }>(`/sessions/${key}/idle-stop/resume`, { notice_id }),
  stop: (key: string) => post<{ stopped: boolean }>(`/sessions/${key}/stop`),
  resume: (key: string) =>
    post<{
      resumed: boolean;
      carried_conversation?: boolean;
      // native: the harness resumed its own conversation; brief: fresh
      // conversation seeded with reconstructed notes; none: fresh, no context.
      context?: "native" | "brief" | "none";
    }>(`/sessions/${key}/resume`),
  archive: (key: string) =>
    post<{ archived: boolean }>(`/sessions/${key}/archive`),
  remove: (key: string, force = false) =>
    fetch(`/sessions/${key}`, {
      method: "DELETE",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ force }),
    }).then(async (r) => ({
      status: r.status,
      ...((await r.json()) as {
        deleted?: boolean;
        unmerged_commits?: number;
        branch?: string | null;
      }),
    })),
  clearTerminated: () =>
    post<{ cleared: number }>("/sessions/clear-terminated"),
  checkpointPlan: (key: string) => get<CheckpointPlan>(`/sessions/${key}/checkpoint-plan`, undefined, { authed: true }),
  checkpoint: (key: string, label: string, requestId?: string, selection?: CheckpointSelection) =>
    post<CheckpointRecord>(
      `/sessions/${key}/checkpoint`,
      { label, ...(requestId ? { request_id: requestId } : {}), ...(selection ? { selection } : {}) },
    ),
  checkpointAttempt: async (key: string, requestId: string, signal?: AbortSignal): Promise<CheckpointAttemptReceipt | null> => {
    const response = await fetch(`/sessions/${key}/checkpoint-attempts/${encodeURIComponent(requestId)}`, { headers: authHeaders(), signal });
    if ([401, 403, 404, 405, 410, 501].includes(response.status)) return null;
    if (!response.ok) throw new Error("Checkpoint result lookup failed");
    return response.json();
  },
  timeline: (key: string, kinds = "", before = "") =>
    get<TimelinePage>(`/sessions/${key}/timeline?${new URLSearchParams({ kinds, before, limit: "50" })}`, undefined, { authed: true }),
  checkpoints: (key: string) =>
    get<{ checkpoints: CheckpointRecord[]; checkpoint_clock?: CheckpointClock; checkpoint_activity?: CheckpointActivity; context_evidence?: ContextEvidence }>(`/sessions/${key}/checkpoints`),
  spotlight: (key: string) =>
    post<{ synced_files: string[] }>(`/sessions/${key}/spotlight`),
  sessionEvents: (key: string) =>
    get<{ events: RawEvent[] }>(`/sessions/${key}/events`),
};

interface RawEvent {
  _id: string;
  _ts: number;
  event_type?: string;
  session_key?: string;
  session_id?: string;
  uvs_session_id?: string;
  tool_name?: string;
}

export interface TimelineEntry {
  id: string; ts: number; kind: string; one_line: string;
  detail: { text?: string; summary?: string; summary_state?: string; bucket?: string;
    answer?: string; removed?: boolean; from_harness?: string; to_harness?: string; model?: string };
  refs: { source: string; id: string }[];
}
export interface TimelinePage {
  summary: { text: string; updated_at: number | null; total: number; counts: Record<string, number> };
  entries: TimelineEntry[]; next_cursor: string | null;
}
export interface ContextEvidence {
  state: "available" | "unavailable";
  reason: string | null;
  context_window_tokens: number | null;
  last_compaction_at: string | null;
  history_scope: "complete" | "recent" | null;
}
export interface CheckpointActivity {
  state: "known" | "never" | "unknown";
  checkpoint_id: string | null;
  events_since_capture: number | null;
  event_filter: "work-v1" | "all-events" | null;
  reason: string | null;
}

export interface CheckpointWorkProgress {
  stage: "checking" | "writing" | "reviewing" | "repairing" | "reconciling" | "saving";
  completed?: number;
  total?: number;
}
export interface CheckpointAttemptReceipt {
  progress?: CheckpointWorkProgress;
  request_id: string;
  state: "running" | "complete" | "failed" | "interrupted";
  result?: CheckpointRecord;
  error?: string;
}
export interface CheckpointAttemptCoverage {
  state: "incomplete"; scope: "refresh_attempt"; revision_ids: string[];
  available_records: number; eligible_records: number; summarized_records: number; pending_records: number; reference_only_records: number;
}
export interface CheckpointRecord {
  request_id?: string;
  summary_update?: { state: "updated" | "reused" | "partial" | "failed"; reason?: string | null; diagnostic?: string | null; attempted_at?: number; revision_id?: string | null; span_coverage?: CheckpointAttemptCoverage };
  format?: string;
  saved?: boolean;
  summary_state?: string;
  summary_source_at?: number | null;
  summary_origin?: "generated" | "owner-reviewed";
  handoff_eligible?: boolean;
  coverage?: { state?: string; events?: number; expected_events?: number };
  reason_codes?: string[];
  export_reason?: string;
  id: string;
  label: string;
  summary: string;
  created_at: number;
  record: {
    summary_ref?: string | null;
    memory_source?: unknown;
    memory_sources?: unknown[];
    memory_retention?: string;
    // An "Automatic checkpoints off" entry: messages written then are not summarized.
    gap?: { periods: [number, number][]; records: number; first_at: number; last_at: number };
    handoff?: { method?: string; packet_hash?: string; summary_revision_id?: string | null; eligible_records?: number; summarized_records?: number; reference_only_records?: number; included_records?: number; omitted_records?: number };
    intention?: string;
    prompts: string[];
    files: { path: string; edits: number }[];
    tools: { tool: string; count: number }[];
    commands?: string[];
    event_count: number;
    git?: boolean;
    repo?: string;
    branch?: string;
  };
}

export type { RawEvent };

export type ForkMergeHistory = ForkMergeRecord & { child: string; parent: string; createdAt: number; parentDeleted: boolean };
async function mergeRead<T>(key: string, suffix: string): Promise<T> {
  const local = splitSessionRef(key).key;
  const response = await sessionFetch(key, `/sessions/${encodeURIComponent(local)}/${suffix}`, { headers: authHeaders(), cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? "Could not load merge history");
  return data;
}
export const forkMergeHistory = (key: string) => mergeRead<{ merges: ForkMergeHistory[] }>(key, "merges");
export function agentMergeService(key: string): AgentMergeService {
  const path = `/sessions/${encodeURIComponent(splitSessionRef(key).key)}/agent-merge`;
  return {
    targets: () => mergeRead<{ destinations: MergeTarget[] }>(key, "agent-merge"),
    preview: target => post<AgentMergePreview>(path + "/preview", { target }, key),
    send: draft => post<AgentMergeRecord>(path, draft, key),
    history: () => mergeRead<{ merges: AgentMergeRecord[] }>(key, "agent-merges"),
  };
}

export function forkMergeService(key: string): ForkMergeService {
  return {
    preview: () => mergeRead<ForkMergePreview>(key, "merge"),
    send: draft => post<ForkMergeRecord>(`/sessions/${encodeURIComponent(splitSessionRef(key).key)}/merge`, draft, key),
    status: async id => {
      const record = (await forkMergeHistory(key)).merges.find(row => row.id === id);
      if (!record) throw new Error("Merge record is unavailable");
      return record;
    },
  };
}

export function conversationRecoveryService(key: string): ConversationRecoveryService {
  const path = `/sessions/${encodeURIComponent(splitSessionRef(key).key)}/conversation-`;
  return {
    identity: () => get<ConversationIdentity>(path + "recovery", key, { authed: true }),
    candidates: () => get<ConversationCandidates>(path + "candidates", key, { authed: true }),
    installHooks: () => post<ConversationIdentity>(path + "hooks", {}, key),
    detach: async revision => {
      const value = await post<ConversationIdentity>(path + "detach", { revision }, key);
      window.dispatchEvent(new Event("conversation-recovery-changed"));
      window.dispatchEvent(new Event("remote-sessions-refresh"));
      return value;
    },
    adopt: async (handle, revision) => {
      const value = await post<ConversationIdentity>(path + "adopt", { handle, revision }, key);
      window.dispatchEvent(new Event("conversation-recovery-changed"));
      window.dispatchEvent(new Event("remote-sessions-refresh"));
      return value;
    },
  };
}
