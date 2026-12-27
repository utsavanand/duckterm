import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AutopilotPage, WorkspaceFlows } from "./Autopilot";
import { AutopilotOverview, AutopilotRunDetail, HandRun, WorkspaceFlowsData } from "./autopilotApi";

const sent: { method: string; path: string; body: unknown }[] = [];
let overview: AutopilotOverview;
let workspaceFlows: WorkspaceFlowsData;
let handRuns: HandRun[];

// What GET /api/autopilot/runs/<id> adds to a listed run (runs.detail).
function detail(id: string): AutopilotRunDetail {
  const run = overview.runs.find(r => r.id === id)!;
  return {
    ...run, ended_at: run.started_at + 376_000, tokens: 424_000, gates: [], loops: { check: 1 },
    attempts: [
      { step: "spec", attempt: 1, kind: "run", status: "completed", exit: 0, choice: null,
        reason: "I wrote the spec.\n\nIt moves colours into **variables**.", started_at: 1000, finished_at: 1047 },
      { step: "build", attempt: 1, kind: "run", status: "completed", exit: 1, choice: null,
        reason: "Tests failed in test_badge.py.", started_at: 1047, finished_at: 1324 },
    ],
    issue_body: "The badge stays after closing all items.\n\n![](https://tracker.example/p.gif)",
    spec: "# Spec: inbox badge\n\n## Problem\n\nThe count is read too early.", spec_path: `docs/autopilot/${run.item.number}.md`,
    changes: {
      files: [{ path: "web/src/inbox.ts", added: 2, removed: 1, binary: false }],
      patch: "diff --git a/web/src/inbox.ts b/web/src/inbox.ts\nindex 1..2 100644\n--- a/web/src/inbox.ts\n+++ b/web/src/inbox.ts\n@@ -1,2 +1,3 @@\n-const n = list.length;\n+const n = answer.count;\n+badge(n);\n keep();\n",
      cut: false,
    },
  };
}

beforeEach(() => {
  sent.length = 0;
  handRuns = [];
  workspaceFlows = {
    repos: ["o/duckterm", "o/reports"],
    automations: [{ id: "autopilot/issue-to-merge", kit: "autopilot", name: "issue-to-merge", description: "Specs and builds a fix.",
      triggers: ["github-issue"], gated: true },
    { id: "sample/review-on-pr", kit: "sample", name: "review-on-pr", description: "Reviews each pull request.",
      triggers: ["github-pr"], gated: false }],
    kit_errors: {},
    commands: ["/build", "/ship"],
    hand_runs: [{ run_id: "r-9", flow: "autopilot/ship", state: "running", started_at: Date.now() / 1000 - 120,
      current: { step: "tests" }, steps_done: 2, inputs: { spec: "Release 0.4.244" }, agent: "release-dev" }],
  };
  overview = {
    flows: [{ id: "autopilot/issue-to-merge", kit: "autopilot", name: "issue-to-merge", description: "Specs and builds a fix.",
      triggers: ["github-issue", "jira-issue", "slack-message"], gated: true }],
    triggers: {
      "github-issue": { needs: "github", available: true }, "github-pr": { needs: "github", available: false },
      "github-ci": { needs: "github", available: false }, "jira-issue": { needs: "jira", available: false },
      "slack-message": { needs: "slack", available: false }, schedule: { needs: null, available: false },
    },
    autopilots: [],
    runs: [{ id: "r1", autopilot: "ap-1", autopilot_name: "duckterm issues", workspace: "Team", flow: "autopilot/issue-to-merge", repo: "o/duckterm",
      trigger: "github-issue", item: { number: 41, title: "Inbox badge stays", url: "https://github.com/o/duckterm/issues/41", started_by: "maintainer" },
      branch: "autopilot/r1", state: "failed", started_at: Date.now(), error: "Docker is not running", steps: [{ step: "spec", attempt: 1, exit: 0, choice: null }] },
    { id: "r2", autopilot: "ap-1", autopilot_name: "duckterm issues", workspace: "Team", flow: "autopilot/issue-to-merge", repo: "o/duckterm",
      trigger: "github-issue", item: { number: 42, title: "Badge colour" }, branch: "autopilot/r2", state: "succeeded", started_at: Date.now() - 1000,
      pushed: true, pr: { number: 450, url: "https://github.com/o/duckterm/pull/450", base: "main" } }],
    summary: { available: true, active: 0, waiting_gate: 0, done_today: 0, merged_today: 0, failed_today: 1, tokens_today: 0 },
    problems: [],
  };
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const path = String(input), method = init?.method ?? "GET";
    sent.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const body = path === "/api/autopilot" || path.startsWith("/api/autopilot?workspace=") ? overview
      : path.startsWith("/api/autopilot/workspace?name=") ? workspaceFlows
      : path === "/api/autopilot/hand-runs" ? handRuns
      : path === "/api/autopilot/repositories" ? ["o/duckterm", "o/uv-suite"]
      : path === "/folders" ? { folders: ["Team", "Docs"] }
      : method === "POST" && path === "/api/autopilot/autopilots" ? { id: "ap-2" }
      : path.endsWith("/merge/challenge") ? { payload: "duckterm-approve v1\nhead=abc" }
      : path.endsWith("/transcript") ? { kept: true, events: [
        { kind: "tool", name: "Bash", text: "pytest -q tests/test_row.py", error: false },
        { kind: "result", name: "", text: "1 failed", error: true },
        { kind: "message", name: "", text: "<img src=x onerror=alert(1)> Fixed it.", error: false }] }
      : path.endsWith("/auto-merge/challenge") ? { payload: "duckterm-approve v1\npr=auto-merge" }
      : path.startsWith("/api/autopilot/runs/") && method === "GET" ? detail(path.split("/").pop()!)
      : path.endsWith("/backlog") ? { issues: [7, 8] }
      : {};
    return new Response(JSON.stringify(body), { status: 200 });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function mount() {
  render(<AutopilotPage />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
}

// Automations are set up in a workspace's Flows tab, from what its MetaHarnesses offer.
async function mountWorkspace() {
  workspaceFlows.automations = overview.flows;
  workspaceFlows.repos = ["o/duckterm", "o/uv-suite"];
  render(<WorkspaceFlows workspace="Team" />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
}

async function setUp(flow = "Issue to merge") {
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "New automation" })); });
  const item = screen.getAllByRole("heading", { level: 3 }).find(h => h.textContent === flow)!.closest(".ap-item") as HTMLElement;
  await act(async () => { fireEvent.click(within(item).getByRole("button", { name: "Choose" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
}

it("sets up a listed flow with only the triggers that exist, and labels as a list", async () => {
  overview.defaults = { path_rules: ["*auth*", "*.sql"] };
  await mountWorkspace();
  await setUp();
  expect(screen.getByRole("checkbox", { name: /GitHub issues/ })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: /Jira issues/ })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: /Slack messages/ })).toBeDisabled();
  const dialog = screen.getByRole("heading", { name: "Set up Issue to merge" }).closest("div")!.parentElement as HTMLElement;
  expect(within(dialog).queryByText(/by hand/i)).toBeNull();
  expect(screen.queryByLabelText("Workspace")).toBeNull();  // the tab's own workspace
  fireEvent.change(screen.getByLabelText(/^Repository/), { target: { value: "o/uv-suite" } });
  fireEvent.change(screen.getByLabelText("Labels"), { target: { value: "autopilot, bug ," } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
  expect(screen.getByText("GitHub issues labelled autopilot, bug")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Turn on" })); });
  const create = sent.find(r => r.method === "POST");
  expect(create?.body).toEqual({
    flow: "autopilot/issue-to-merge", name: "uv-suite issue to merge", workspace: "Team", repo: "o/uv-suite", issue_repo: "",
    triggers: { "github-issue": { labels: ["autopilot", "bug"] } },
    approvals: { spec_on_visible: true }, budget_m: 5, max_runs: 2, test_command: "",
    auto_merge: "off", paths: ["*auth*", "*.sql"], merge_by: "autopilot",
  });
});

it("takes issues from another repository and warns when another autopilot would pick up the same issue", async () => {
  overview.autopilots = [{ id: "ap-1", on: true, created_at: 0, flow: "autopilot/issue-to-merge", name: "duckterm issues", repo: "o/duckterm",
    workspace: "", triggers: { "github-issue": { labels: ["autopilot"] } }, approvals: { spec_on_visible: false },
    budget_m: 5, max_runs: 2, active: 0, watch: {} }];
  await mountWorkspace();
  await setUp();
  fireEvent.change(screen.getByLabelText(/^Repository/), { target: { value: "o/uv-suite" } });
  fireEvent.change(screen.getByLabelText("Issues from"), { target: { value: "o/duckterm" } });
  expect(screen.getByText(/duckterm issues also watches o\/duckterm for “autopilot”/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Labels"), { target: { value: "uv" } });
  expect(screen.queryByText(/also watches/)).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
  expect(screen.getByText("· issues from o/duckterm")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Turn on" })); });
  expect(sent.find(r => r.method === "POST")?.body).toMatchObject({ repo: "o/uv-suite", issue_repo: "o/duckterm" });
});

it("a save refused for an empty code repository goes back and shows why under that field", async () => {
  const refusal = "o/uv-suite has no commits on its default branch, so a run has nothing to clone. It looks like an issues-only repository — are the code repository and the issue repository swapped?";
  const answer = vi.mocked(fetch).getMockImplementation()!;
  vi.mocked(fetch).mockImplementation(async (input, init) => init?.method === "POST"
    ? new Response(JSON.stringify({ error: refusal }), { status: 400 }) : answer(input, init));
  await mountWorkspace();
  await setUp();
  fireEvent.change(screen.getByLabelText(/^Repository/), { target: { value: "o/uv-suite" } });
  expect(screen.getByText("Issues in o/uv-suite with any of these labels, labelled from now on.")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Issues from"), { target: { value: "o/duckterm" } });
  expect(screen.getByText("Issues in o/duckterm with any of these labels, labelled from now on.")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Turn on" })); });
  const field = screen.getByText("Repository").closest("label")!;
  expect(within(field).getByRole("alert")).toHaveTextContent(refusal);
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  fireEvent.change(within(field).getByRole("combobox"), { target: { value: "o/duckterm" } });
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.change(within(field).getByRole("combobox"), { target: { value: "o/uv-suite" } });
  expect(screen.queryByRole("alert")).toBeNull();
});

it("an edit that changes the labels asks whether open issues that now match should run", async () => {
  overview.autopilots = [{ id: "ap-1", on: true, created_at: 0, flow: "autopilot/issue-to-merge", name: "kaho reports", repo: "o/duckterm",
    workspace: "", triggers: { "github-issue": { labels: ["autopilot"] } }, approvals: { spec_on_visible: false },
    budget_m: 5, max_runs: 2, active: 0, watch: {} }];
  await mountWorkspace();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Edit" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
  expect(sent.some(r => r.path.endsWith("/backlog"))).toBe(false);
  expect(screen.queryByText(/open issues/)).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Back" })); });
  fireEvent.change(screen.getByLabelText("Labels"), { target: { value: "autopilot, bug" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
  expect(sent.find(r => r.path.endsWith("/backlog"))?.body).toMatchObject({ triggers: { "github-issue": { labels: ["autopilot", "bug"] } } });
  expect(screen.getByText("2 open issues in o/duckterm match the new settings")).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: /Only new ones/ })).toBeChecked();
  fireEvent.click(screen.getByRole("radio", { name: /Run them/ }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(sent.find(r => r.method === "PATCH")?.body).toMatchObject({ backlog: "run", triggers: { "github-issue": { labels: ["autopilot", "bug"] } } });
});

it("cannot go past triggers with none turned on", async () => {
  await mountWorkspace();
  await setUp();
  fireEvent.click(screen.getByRole("checkbox", { name: /GitHub issues/ }));
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  expect(screen.getByText("Turn on at least one trigger")).toBeInTheDocument();
});

async function openRow(title: string) {
  await act(async () => { fireEvent.click(screen.getByText(title).closest("tr")!); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
}

it("a run row opens the run: each step with its time and output, the error and the issue", async () => {
  await mount();
  expect(within(screen.getByText("Inbox badge stays").closest("tr")!).getByText("Failed")).toBeInTheDocument();
  await openRow("Inbox badge stays");
  expect(sent.map(r => r.path)).toContain("/api/autopilot/runs/r1");
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("#41 Inbox badge stays");
  expect(screen.getByRole("alert")).toHaveTextContent("Docker is not running");
  expect(screen.getByRole("link", { name: "issue #41" })).toHaveAttribute("href", "https://github.com/o/duckterm/issues/41");
  expect(screen.getByText(/took 6 min 16 s/)).toBeInTheDocument();
  expect(screen.getByTitle("not pushed to GitHub")).toHaveTextContent("branch autopilot/r1 on this Mac");
  expect(screen.getByText("424k")).toBeInTheDocument();

  const [spec, build] = within(screen.getByRole("list")).getAllByRole("button");
  expect(spec).toHaveTextContent("specClaude CodeI wrote the spec.47 s");
  expect(build).toHaveTextContent("4 min 37 s");
  expect(build).toHaveClass("ap-sel");
  expect(screen.getByText("Tests failed in test_badge.py.", { selector: ".ap-doc p" })).toBeInTheDocument();
  await act(async () => { fireEvent.click(spec); });
  expect(screen.getByText("variables", { selector: "strong" })).toBeInTheDocument();

  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Issue activity" })); });
  expect(screen.getByText(/Nothing posted yet/)).toBeInTheDocument();
  expect(screen.getByText("The badge stays after closing all items.")).toBeInTheDocument();
  // an outside author wrote the issue: opening the run must not fetch their image
  expect(document.body.innerHTML).not.toContain("tracker.example");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "← Autopilot" })); });
  expect(screen.getByText("Badge colour")).toBeInTheDocument();
});

it("a run's spec and changes tabs show the spec it wrote and its diff", async () => {
  await mount();
  await openRow("Badge colour");
  expect(screen.getByRole("link", { name: "PR #450" })).toHaveAttribute("href", "https://github.com/o/duckterm/pull/450");
  expect(screen.getByRole("link", { name: "branch autopilot/r2" })).toHaveAttribute("href", "https://github.com/o/duckterm/tree/autopilot/r2");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Spec" })); });
  // the spec is a link to the pull request's body; the copy on this Mac is named, and its text stays folded
  expect(screen.getByRole("link", { name: "In the body of pull request #450" })).toHaveAttribute("href", "https://github.com/o/duckterm/pull/450");
  expect(screen.getByText("docs/autopilot/42.md", { selector: "code" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Problem" }).closest("details")).not.toHaveAttribute("open");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: /^Changes/ })); });
  expect(screen.getByText("const n = answer.count;", { exact: false })).toHaveClass("ap-da");
  expect(screen.getByText("-const n = list.length;")).toHaveClass("ap-dd");
  expect(screen.getByText("@@ -1,2 +1,3 @@")).toHaveClass("ap-dh");
  expect(screen.queryByText(/^index /)).toBeNull();
});

it("a workspace's Flows tab lists its automations, its agents' hand-started flows and its repos", async () => {
  overview.autopilots = [{ id: "ap-1", on: true, created_at: 0, flow: "autopilot/issue-to-merge", name: "duckterm issues", repo: "o/duckterm",
    workspace: "Team/web", triggers: { "github-issue": { labels: ["autopilot"] } }, approvals: { spec_on_visible: false },
    budget_m: 5, max_runs: 2, active: 0, watch: {} }];
  render(<WorkspaceFlows workspace="Team/web" />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(sent.map(r => r.path)).toEqual(expect.arrayContaining(
    ["/api/autopilot?workspace=Team%2Fweb", "/api/autopilot/workspace?name=Team%2Fweb"]));
  const row = screen.getByText("duckterm issues").closest("tr") as HTMLElement;
  expect(within(row).getByText("duckterm")).toBeInTheDocument();
  expect(within(row).getByText("GitHub issues labelled autopilot")).toBeInTheDocument();
  // its newest run (r1, failed) is the last run, and opens it
  expect(within(row).getByText("Failed")).toBeInTheDocument();
  expect(within(row).getAllByRole("button").map(b => b.textContent)).toEqual([expect.stringContaining("Failed"), "On", "Run once…", "Edit"]);
  fireEvent.click(within(row).getByRole("button", { name: "On" }));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(sent.find(r => r.method === "PATCH")?.body).toEqual({ on: false });
  const hand = screen.getByText("release-dev").closest("tr") as HTMLElement;
  expect(within(hand).getByText("/ship")).toBeInTheDocument();
  expect(within(hand).getByText("Release 0.4.244")).toBeInTheDocument();
  expect(within(hand).getByText("Running · tests")).toBeInTheDocument();
  expect(screen.getByText("/build /ship")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Git repos" })).toBeInTheDocument();
  expect(screen.getByText("o/reports")).toBeInTheDocument();
});

it("New automation picks from the workspace's MetaHarnesses and sets up on its repos only", async () => {
  workspaceFlows.kit_errors = { triage: "label-issues has a trigger type DuckTerm doesn't know" };
  render(<WorkspaceFlows workspace="Team/web" />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  fireEvent.click(screen.getByRole("button", { name: "New automation" }));
  const picker = screen.getByRole("heading", { name: "New automation" }).closest("div")!.parentElement as HTMLElement;
  // a trigger DuckTerm doesn't watch yet can't be chosen
  expect(within(picker).getAllByRole("button", { name: "Choose" })).toHaveLength(1);
  expect(within(picker).getByText("Soon")).toBeInTheDocument();
  expect(within(picker).getByText(/enabled in this workspace: autopilot, sample/)).toBeInTheDocument();
  // a broken MetaHarness says why instead of vanishing
  expect(picker.textContent).toContain(
    "Can't list triage's automations (label-issues has a trigger type DuckTerm doesn't know). Fix it, then review it again");
  fireEvent.click(within(picker).getByRole("button", { name: "Choose" }));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(screen.getByRole("heading", { name: "Set up Issue to merge" })).toBeInTheDocument();
  expect(screen.queryByText("Workspace")).toBeNull();
  const repo = screen.getByText("Repository").closest("label")!.querySelector("select") as HTMLSelectElement;
  expect([...repo.options].map(o => o.value)).toEqual(["o/duckterm", "o/reports"]);
  // the whole account's repositories aren't asked for here
  expect(sent.map(r => r.path)).not.toContain("/api/autopilot/repositories");
});

it("a workspace with no automations enabled says so instead of offering New automation", async () => {
  workspaceFlows.automations = [];
  render(<WorkspaceFlows workspace="Team/web" />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(screen.queryByRole("button", { name: "New automation" })).toBeNull();
  expect(screen.getByText("No MetaHarness enabled here has automations")).toBeInTheDocument();
});

it("an empty page sets nothing up: it says automations are added in a workspace", async () => {
  overview.runs = [];
  await mount();
  expect(screen.queryByRole("button", { name: /Set up|New automation/ })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Runs" })).toBeNull();
  expect(screen.getByText(/Automations are set up in a workspace/)).toBeInTheDocument();
});

it("the page watches by workspace: what needs you, what runs, what's watching, with a way to each workspace", async () => {
  const opened: string[] = [];
  overview.autopilots = [{ id: "ap-1", on: true, created_at: 0, flow: "autopilot/issue-to-merge", name: "duckterm issues", repo: "o/duckterm",
    workspace: "Team", triggers: { "github-issue": { labels: ["autopilot"] } }, approvals: { spec_on_visible: false },
    budget_m: 5, max_runs: 2, active: 0, watch: { checked_at: Date.now() - 60_000 } },
  { id: "ap-3", on: false, created_at: 0, flow: "autopilot/issue-to-merge", name: "paused one", repo: "o/x",
    workspace: "Team", triggers: {}, approvals: { spec_on_visible: false }, budget_m: 5, max_runs: 2, active: 0, watch: {} }];
  handRuns = [{ run_id: "r-9", flow: "autopilot/ship", state: "running", started_at: Date.now() / 1000, current: { step: "tests" },
    steps_done: 2, inputs: { spec: "Release 0.4.244" }, agent: "release-dev", workspace: "Docs" },
  // waiting at a gate in its session: shown in its group, not counted as Needs you, which lists autopilot gates
  { run_id: "r-8", flow: "autopilot/build", state: "waiting_gate", started_at: Date.now() / 1000, current: { step: "signoff" },
    steps_done: 1, inputs: {}, agent: "autopilot-dev", workspace: "Docs" }];
  render(<AutopilotPage onOpenWorkspace={ws => opened.push(ws)} />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(screen.getByText("need you", { exact: false }).closest(".ap-counts")).toHaveTextContent("0 need you1 running1 automation on");
  expect(screen.getByText("/build").closest("tr")).toHaveTextContent("Needs you");
  const team = screen.getByRole("region", { name: "Team" });
  expect(within(team).getByText("duckterm issues").closest("tr")).toHaveTextContent("Watchingduckterm issuesducktermchecked 1 min ago");
  expect(within(team).queryByText("paused one")).toBeNull();
  const docs = screen.getByRole("region", { name: "Docs" });
  expect(within(docs).getByText("/ship").closest("tr")).toHaveTextContent("Running · tests/shipby release-devRelease 0.4.244");
  expect(screen.queryByRole("button", { name: /Set up|Edit|Run once|Pause/ })).toBeNull();
  fireEvent.click(within(team).getByRole("button", { name: "Automations in this workspace" }));
  expect(opened).toEqual(["Team"]);
});

function waitingRun() {
  overview.runs.unshift({ id: "r3", autopilot: "ap-1", autopilot_name: "duckterm issues", workspace: "Team", flow: "autopilot/issue-to-merge",
    repo: "o/duckterm", trigger: "github-issue", item: { number: 43, title: "Row stuck" }, branch: "autopilot/r3", state: "waiting_gate",
    started_at: Date.now(), classification: { surfaces: ["server"], security: { level: "touches", areas: ["auth"] }, ai: "deterministic", data: "none" },
    gate: { step: "spec-gate", question: "Approve the fix spec?", choices: ["approve", "revise", "reject"], shown: "# Fix", shown_sha256: "5eb1",
      why: "security touches auth", asked_at: Date.now() - 12 * 60_000 } });
}

it("a spec waiting for approval says why the policy asked, and approving answers that gate", async () => {
  waitingRun();
  await mount();
  const card = screen.getByText("Spec approval").closest("article")!;
  expect(within(card).getByRole("button", { name: "#43 Row stuck" })).toBeInTheDocument();
  expect(card).toHaveTextContent("Required because: security touches auth. No code written yet; the sandbox is stopped.");
  expect(within(card).getByText("security")).toHaveClass("ap-risk-sec");
  expect(within(card).getByText("waiting 12 min")).toBeInTheDocument();
  await act(async () => { fireEvent.click(within(card).getByRole("button", { name: "Approve" })); });
  expect(sent.find(r => r.method === "POST")).toEqual({ method: "POST", path: "/api/autopilot/runs/r3/gate", body: { step: "spec-gate", answer: "approve", shown_sha256: "5eb1" } });
});

it("rejecting a spec sends it back with the note, or ends the run", async () => {
  waitingRun();
  await mount();
  const card = screen.getByText("Spec approval").closest("article")!;
  fireEvent.click(within(card).getByRole("button", { name: "Reject with note" }));
  const send = screen.getByRole("button", { name: "Send back" });
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Note for the spec step"), { target: { value: "Keep the cap." } });
  await act(async () => { fireEvent.click(send); });
  expect(sent.filter(r => r.method === "POST").map(r => r.body)).toEqual([{ step: "spec-gate", answer: "revise", note: "Keep the cap.", shown_sha256: "5eb1" }]);
});

it("a run's steps name what ran each one: Claude Code, Codex, a script or you", async () => {
  await mount();
  overview.runs[0].state = "succeeded";
  const base = detail("r1");
  const at = { status: "completed", exit: 0, choice: null, reason: "", started_at: 1, finished_at: 2 };
  const attempts = [
    { ...at, step: "spec", attempt: 1, kind: "run", harness: "claude-code", reason: "Raised `CLOSE_TIMEOUT` in **audio_capture.py**." },
    { ...at, step: "tests", attempt: 1, kind: "exec", harness: null, choice: "skipped", reason: "no test command set" },
    { ...at, step: "qa", attempt: 1, kind: "decide", harness: "codex" },
    { ...at, step: "spec-gate", attempt: 1, kind: "gate", harness: null },
    { ...at, step: "checks", attempt: 1, kind: "parallel", harness: null },
  ];
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => new Response(JSON.stringify(
    String(input).startsWith("/api/autopilot/runs/") ? { ...base, attempts } : overview), { status: 200 }));
  await act(async () => { fireEvent.click(screen.getAllByRole("row")[1]); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  const labels = Array.from(document.querySelectorAll(".ap-attempts .ap-att-kind")).map(e => e.textContent);
  expect(labels).toEqual(["Claude Code", "script", "Codex · decides", "your approval", "runs the reviews together"]);
  expect(screen.getByText("Raised CLOSE_TIMEOUT in audio_capture.py.")).toBeInTheDocument();
  // tests with no test command ran nothing: a dashed dot, not a pass
  const dots = Array.from(document.querySelectorAll(".ap-attempts .ap-ic")).map(e => e.className);
  expect(dots).toEqual(["ap-ic ap-ic-done", "ap-ic ap-ic-skipped", "ap-ic ap-ic-done", "ap-ic ap-ic-done", "ap-ic ap-ic-done"]);
});

function mergeWaiting(shadow: boolean) {
  overview.runs.unshift({ id: "r4", autopilot: "ap-1", autopilot_name: "kaho reports", workspace: "", flow: "autopilot/issue-to-merge",
    repo: "o/kaho", trigger: "github-issue", item: { number: 8, title: "Mic stuck" }, branch: "autopilot/r4", state: "waiting_gate",
    started_at: Date.now(), ci: "pass", ci_head: "abcdef1234", pr: { number: 37, url: "https://github.com/o/kaho/pull/37", base: "main" },
    steps: [{ step: "spec-policy", attempt: 1, choice: "skip" }],
    merge_reasons: shadow ? [] : ["user visible"],
    gate: { step: "merge-gate", question: "Merge pull request #37?", choices: ["approve", "reject"], shown: "", asked_at: Date.now(),
      why: shadow ? "auto-approve is off" : "user visible", head: "abcdef1234" } });
}

it("a merge no rule asks about still waits, and the card says why without counting runs", async () => {
  mergeWaiting(true);
  await mount();
  const card = screen.getByText("Merge approval · PR #37").closest("article")!;
  expect(card).toHaveTextContent("No rule needs a person here; it waits because auto-approve is off. CI green on abcdef1.");
  expect(within(card).getByRole("link", { name: "Open PR" })).toHaveAttribute("href", "https://github.com/o/kaho/pull/37");
  const marks = Array.from(screen.getAllByRole("row")[1].querySelectorAll(".ap-g")).map(e => e.className);
  expect(marks).toEqual(["ap-g ap-g-skip", "ap-g ap-g-wait", "ap-g ap-g-skip"]);
});

it("in a browser a merge can be rejected but not approved: Touch ID needs the Mac app", async () => {
  mergeWaiting(false);
  await mount();
  const card = screen.getByText(/Merge approval · PR #37/).closest("article")!;
  expect(card).toHaveTextContent("Required because: user visible.");
  expect(within(card).queryByRole("button", { name: /Approve/ })).toBeNull();
  expect(card).toHaveTextContent("Approve with Touch ID in the Mac app");
  await act(async () => { fireEvent.click(within(card).getByRole("button", { name: "Reject" })); });
  expect(sent.find(r => r.method === "POST")?.body).toEqual({ step: "merge-gate", answer: "reject" });
});

it("in the Mac app, approving a merge signs the server's challenge with Touch ID", async () => {
  const sign = vi.fn(async () => "sig-1");
  vi.stubGlobal("webkit", { messageHandlers: { approval: { postMessage: async (m: { operation: string; payload?: string }) =>
    m.operation === "sign" ? sign() : "key" } } });
  vi.stubGlobal("__rubbertermDesktop", { canApprove: true, targets: [] });
  mergeWaiting(true);
  await mount();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve with Touch ID" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(sign).toHaveBeenCalledTimes(1);
  expect(sent.filter(r => r.method === "POST").map(r => [r.path, r.body])).toEqual([
    ["/api/autopilot/runs/r4/merge/challenge", {}],
    ["/api/autopilot/runs/r4/merge/approve", { payload: "duckterm-approve v1\nhead=abc", signature: "sig-1" }],
  ]);
});

it("an ended run runs again from a step it reached and offers no cancel", async () => {
  await mount();
  const base = detail("r1");
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    sent.push({ method: init?.method ?? "GET", path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const body = path === "/api/autopilot/runs/r1" ? { ...base, state: "failed", rerun_steps: ["triage", "spec", "build"] } : overview;
    return new Response(JSON.stringify(body), { status: 200 });
  });
  await openRow("Inbox badge stays");
  expect(screen.queryByRole("button", { name: "Cancel run" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Rerun from step…" }));
  expect(screen.getByLabelText("Start again at")).toHaveValue("build");
  fireEvent.change(screen.getByLabelText("Start again at"), { target: { value: "spec" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Rerun" })); });
  expect(sent.find(r => r.method === "POST")).toEqual({ method: "POST", path: "/api/autopilot/runs/r1/rerun", body: { step: "spec" } });
});

it("a step's full transcript shows its tool calls and the model's words as plain text", async () => {
  await mount();
  await openRow("Badge colour");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Full transcript" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  const lines = Array.from(document.querySelectorAll(".ap-transcript li")).map(li => [li.className, li.textContent]);
  expect(lines).toEqual([
    ["ap-tr-tool", "Bash pytest -q tests/test_row.py"],
    ["ap-tr-result ap-tr-bad", "1 failed"],
    ["ap-tr-message", "<img src=x onerror=alert(1)> Fixed it."],
  ]);
  expect(document.querySelector(".ap-transcript img")).toBeNull();
});

it("Read spec opens the run on its Spec tab", async () => {
  waitingRun();
  await mount();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read spec" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(screen.getByRole("tab", { name: "Spec" })).toHaveAttribute("aria-selected", "true");
});

it("when nothing waits, Needs you says so instead of disappearing", async () => {
  await mount();
  const section = screen.getByRole("heading", { name: "Needs you" }).closest("section")!;
  expect(section).toHaveTextContent("Nothing is waiting for you. Runs that need an approval appear here.");
});

function ciFlow() {
  overview.flows.push({ id: "autopilot/fix-failing-ci", kit: "autopilot", name: "fix-failing-ci",
    description: "Fixes CI when it fails on a branch.", triggers: ["github-ci"], gated: false });
  overview.triggers["github-ci"].available = true;
}

it("setting up Fix failing CI asks for the branch and says every merge is yours", async () => {
  ciFlow();
  await mountWorkspace();
  await setUp("Fix failing CI");
  expect(screen.getByRole("checkbox", { name: /Failed CI runs/ })).toBeChecked();
  expect(screen.getByLabelText("Branch")).toHaveValue("main");
  fireEvent.change(screen.getByLabelText("Branch"), { target: { value: " release " } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
  expect(screen.getByText("Failed CI on release")).toBeInTheDocument();
  expect(screen.getByText("You approve every merge.")).toBeInTheDocument();
  // no spec to approve and no auto-merge to earn; path rules have nothing to raise
  expect(screen.queryByRole("checkbox", { name: /spec/ })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: /merge/i })).toBeNull();
  expect(screen.queryByText("Path rules")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Turn on" })); });
  expect(sent.find(r => r.method === "POST")?.body).toMatchObject({
    flow: "autopilot/fix-failing-ci", name: "duckterm fix failing CI", triggers: { "github-ci": { branch: "release" } },
  });
});

it("Run once on a CI autopilot fixes its branch without asking for an issue", async () => {
  ciFlow();
  overview.autopilots = [{ id: "ap-2", on: true, created_at: 0, flow: "autopilot/fix-failing-ci", name: "duckterm CI", repo: "o/duckterm",
    workspace: "", triggers: { "github-ci": { branch: "main" } }, approvals: { spec_on_visible: false },
    budget_m: 5, max_runs: 2, active: 0, watch: {} }];
  await mountWorkspace();
  const row = screen.getByText("duckterm CI").closest("tr") as HTMLElement;
  expect(within(row).getByText("Failed CI on main")).toBeInTheDocument();
  // fixing CI never earns auto-merge, so there is no shadow count to show
  expect(row).toHaveTextContent("you merge every fix");
  expect(row).not.toHaveTextContent("so far");
  await act(async () => { fireEvent.click(within(row).getByRole("button", { name: "Run once…" })); });
  expect(screen.queryByLabelText(/Issue number/)).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Start" })); });
  expect(sent.find(r => r.path === "/api/autopilot/autopilots/ap-2/run")?.body).toEqual({});
});

it("a CI fix's run shows the failed commit, the cause and the failing log", async () => {
  overview.runs.unshift({ id: "r4", autopilot: "ap-2", autopilot_name: "duckterm CI", workspace: "", flow: "autopilot/fix-failing-ci",
    repo: "o/duckterm", trigger: "github-ci", base: "main",
    item: { number: null, title: "CI failed on main: Bump kaho", url: "https://github.com/o/duckterm/commit/bbbbbbbbb", sha: "bbbbbbbbb" },
    branch: "autopilot/r4", state: "succeeded", started_at: Date.now() });
  const plain = detail;
  await mount();
  expect(screen.getAllByRole("columnheader").map(h => h.textContent)).toEqual(["Issue", "Progress", "State", "Gates", "Tokens", "Started"]);
  // no spec approval on a CI fix: only the merge and deploy marks
  const ciRow = screen.getByRole("row", { name: /CI failed on main: Bump kaho/ });
  expect(Array.from(ciRow.querySelectorAll(".ap-g")).map(e => e.textContent)).toEqual(["M", "D"]);
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    sent.push({ method: init?.method ?? "GET", path, body: undefined });
    const body = path === "/api/autopilot/runs/r4"
      ? { ...plain("r4"), spec: "The version check reads kaho.py.", issue_body: "", ci_log: "## tests: failure\nversion mismatch: kaho.py says 2.4.7" }
      : overview;
    return new Response(JSON.stringify(body), { status: 200 });
  });
  await openRow("CI failed on main: Bump kaho");
  expect(screen.getByRole("link", { name: "commit bbbbbbb" })).toHaveAttribute("href", "https://github.com/o/duckterm/commit/bbbbbbbbb");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Cause" })); });
  expect(screen.getByText("The version check reads kaho.py.")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Failure" })); });
  expect(screen.getByText(/version mismatch: kaho.py says 2.4.7/, { selector: "pre" })).toBeInTheDocument();
  expect(screen.queryByText(/Posted on the issue/)).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Why these gates" })); });
  expect(screen.getByText(/always asks you before it merges/)).toBeInTheDocument();
});

function earnedAutopilot() {
  overview.autopilots = [{ id: "ap-1", on: true, created_at: 0, flow: "autopilot/issue-to-merge", name: "duckterm issues", repo: "o/duckterm",
    workspace: "", triggers: { "github-issue": { labels: ["autopilot"] } }, approvals: { spec_on_visible: false },
    budget_m: 5, max_runs: 2, active: 0, watch: {}, auto_merge: "off", paths: ["*auth*"] }];
}

async function openEditConfirm() {
  await mountWorkspace();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Edit" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Next" })); });
}

it("in a browser, auto-approve cannot be turned on: it needs Touch ID in the Mac app", async () => {
  earnedAutopilot();
  await openEditConfirm();
  expect(screen.queryByText(/first 10/)).toBeNull();
  expect(screen.getByRole("checkbox", { name: "Auto-approve low-risk merges" })).toBeDisabled();
  expect(screen.getByText(/Turn it on in the Mac app, with Touch ID/)).toBeInTheDocument();
});

it("in the Mac app, turning auto-approve on saves the edit, then signs the setup with Touch ID", async () => {
  const sign = vi.fn(async () => "sig-2");
  vi.stubGlobal("webkit", { messageHandlers: { approval: { postMessage: async (m: { operation: string }) =>
    m.operation === "sign" ? sign() : "key" } } });
  vi.stubGlobal("__rubbertermDesktop", { canApprove: true, targets: [] });
  earnedAutopilot();
  await openEditConfirm();
  fireEvent.click(screen.getByRole("checkbox", { name: "Auto-approve low-risk merges" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  const writes = sent.filter(r => r.method !== "GET");
  expect(writes.map(r => r.path)).toEqual([
    "/api/autopilot/autopilots/ap-1", "/api/autopilot/autopilots/ap-1/auto-merge/challenge", "/api/autopilot/autopilots/ap-1/auto-merge/approve",
  ]);
  expect(writes[0].body).toMatchObject({ auto_merge: "off", paths: ["*auth*"] });  // the edit itself never sets "on"
  expect(writes[2].body).toEqual({ payload: "duckterm-approve v1\npr=auto-merge", signature: "sig-2" });
});

const ISSUE_PLAN = ["triage", "spec", "spec-policy", "spec-gate", "build", "tests", "checks", "verdict", "pr", "ci", "merge-gate", "merging"];
const bars = (title: string) => Array.from(screen.getByRole("row", { name: new RegExp(title) }).querySelectorAll(".ap-bars i"))
  .map(i => i.className.replace("ap-bar-", ""));

it("progress bars follow the steps a merged run took, dashed where the flow went past a gate", async () => {
  // the shape of kaho run 20261129-235830-cb25: no spec gate, QA and security inside checks, merged without a merge approval
  overview.runs = [{ ...overview.runs[1], id: "r9", state: "merged", item: { number: 39, title: "Mic stuck" }, plan: ISSUE_PLAN, ci: "pass",
    pr: { number: 39, url: "", base: "main" },
    steps: ["triage", "spec", "spec-policy", "build", "tests", "security", "qa", "checks", "verdict"].map(step =>
      ({ step, attempt: 1, exit: 0, choice: step === "tests" ? "skipped" : null })) }];
  await mount();
  expect(bars("Mic stuck")).toEqual(["done", "done", "done", "skip", "done", "skip", "done", "done", "done", "done", "skip", "done"]);
  expect(screen.getByRole("row", { name: /Mic stuck/ })).toHaveTextContent("PR #39 merged");
});

it("a live run shows what is left in grey, and a loop shows each attempt", async () => {
  overview.runs = [{ ...overview.runs[1], id: "r9", state: "running", current: "build", item: { number: 7, title: "Loop" }, plan: ISSUE_PLAN, pr: undefined,
    steps: [{ step: "triage", attempt: 1, exit: 0 }, { step: "spec", attempt: 1, exit: 0 }, { step: "spec-policy", attempt: 1, exit: 0, choice: "skip" },
      { step: "build", attempt: 1, exit: 0 }, { step: "tests", attempt: 1, exit: 1 }, { step: "build", attempt: 2, exit: null }] }];
  await mount();
  expect(bars("Loop")).toEqual(["done", "done", "done", "skip", "done", "fail", "now", "todo", "todo", "todo", "todo", "todo", "todo"]);
  expect(screen.getByRole("row", { name: /Loop/ })).toHaveTextContent("build · attempt 2");
});

it("a run waiting at the spec gate shows it amber, and a failed run drops the steps it never reached", async () => {
  waitingRun();
  overview.runs[0].plan = ISSUE_PLAN;
  overview.runs[0].steps = [{ step: "triage", attempt: 1, exit: 0 }, { step: "spec", attempt: 1, exit: 0 }, { step: "spec-policy", attempt: 1, exit: 0, choice: "gate" }];
  overview.runs[1].plan = ISSUE_PLAN;
  await mount();
  expect(bars("Row stuck")).toEqual(["done", "done", "done", "gate", "todo", "todo", "todo", "todo", "todo", "todo", "todo", "todo"]);
  expect(screen.getByRole("row", { name: /Row stuck/ })).toHaveTextContent("spec approval");
  expect(bars("Inbox badge stays")).toEqual(["skip", "done", "fail"]);
  expect(screen.getByRole("row", { name: /Inbox badge stays/ })).toHaveTextContent("Docker is not running");
});

it("Show filters the runs and All clears it; search narrows by issue number", async () => {
  await mount();
  const failed = screen.getByRole("button", { name: "Failed" });
  await act(async () => { fireEvent.click(failed); });
  expect(failed).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByRole("row", { name: /Badge colour/ })).toBeNull();
  expect(screen.getByRole("row", { name: /Inbox badge stays/ })).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "All" })); });
  expect(screen.getByRole("row", { name: /Badge colour/ })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox", { name: "Search runs" }), { target: { value: "#42" } });
  expect(screen.queryByRole("row", { name: /Inbox badge stays/ })).toBeNull();
  expect(screen.getByText("1 of 2")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox", { name: "Search runs" }), { target: { value: "nothing like this" } });
  expect(screen.getByText("No runs match.")).toBeInTheDocument();
});

function openDetail(extra: Partial<AutopilotRunDetail>, attempts: AutopilotRunDetail["attempts"]) {
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    sent.push({ method: init?.method ?? "GET", path, body: undefined });
    const body = path === "/api/autopilot/runs/r2" ? { ...detail("r2"), attempts, ...extra }
      : path === "/api/autopilot/hand-runs" ? handRuns : overview;
    return new Response(JSON.stringify(body), { status: 200 });
  });
}
const att = (step: string, attempt = 1, exit: number | null = 0, status = "completed") =>
  ({ step, attempt, kind: "run", status, exit, choice: null, reason: `${step} ${attempt}`, started_at: 1000, finished_at: status === "started" ? null : 1060 });

it("a run handed to an agent lists the delivery stages after its steps, with when each began", async () => {
  const at = new Date(2026, 10, 30, 9, 41).getTime();
  Object.assign(overview.runs[1], { plan: ISSUE_PLAN.slice(0, 8).concat(["pr", "ci", "handoff"]), ci: "pass", budget_m: 5,
    stages: [{ stage: "pr", at }, { stage: "ci", at: at + 60_000 }, { stage: "handoff", at: at + 9 * 60_000 }],
    handoff: { key: "release-dev", name: "release-dev", asked_at: at + 9 * 60_000, sent_at: at + 9 * 60_000 + 5000 },
    outcome: "handed to release-dev" });
  openDetail({ tokens: 1_250_000 }, ["triage", "spec", "spec-policy", "build", "tests", "checks", "verdict"].map(s => att(s)));
  await mount();
  await openRow("Badge colour");
  const names = Array.from(document.querySelectorAll(".ap-attempts .ap-att-name")).map(n => n.childNodes[0].textContent);
  expect(names).toEqual(["triage", "spec", "spec-policy", "build", "tests", "checks", "verdict", "open pull request", "wait for CI", "hand to an agent"]);
  const handoff = screen.getByRole("button", { name: /hand to an agent/ });
  expect(handoff).toHaveTextContent("sent to release-dev");
  expect(handoff).toHaveTextContent(clockOf(at + 9 * 60_000));
  await act(async () => { fireEvent.click(handoff); });
  expect(screen.getByText("in the agent's inbox; it reviews and merges the pull request")).toBeInTheDocument();
  // tiles: merge handed over, tokens against the 5M budget
  expect(screen.getByText(/Merge: handed to release-dev/)).toBeInTheDocument();
  expect(screen.getByText("1.3M").closest(".ap-tile")).toHaveTextContent("1.3M of 5M");
  expect((document.querySelector(".ap-meter i") as HTMLElement).style.width).toBe("25%");
});

const clockOf = (ms: number) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

it("a live run greys the steps still to come and notes a loop back to build", async () => {
  Object.assign(overview.runs[1], { state: "running", current: "build", pr: undefined, pushed: false, plan: ISSUE_PLAN });
  openDetail({}, [att("triage"), att("spec"), att("spec-policy"), att("build"), att("tests", 1, 1), att("build", 2, null, "started")]);
  await mount();
  await openRow("Badge colour");
  expect(screen.getByText("↺ tests failed → back to build")).toBeInTheDocument();
  const todo = Array.from(document.querySelectorAll(".ap-attempts li.ap-todo .ap-att-name")).map(n => n.childNodes[0].textContent);
  expect(todo).toEqual(["checks", "verdict", "open pull request", "wait for CI", "merge approval", "merge"]);
  expect(screen.getByRole("tab", { name: /Steps/ })).toHaveTextContent("Steps6");
  // the newest attempt is the one shown
  expect(screen.getByRole("heading", { name: "build · attempt 2" })).toBeInTheDocument();
});

it("the gates tab shows the highest reading in each field, and Issue activity lists comments with their times", async () => {
  const at = new Date(2026, 10, 30, 8, 5).getTime();
  Object.assign(overview.runs[1], {
    spec_class: { surfaces: ["web"], user_visible: false, regression: { level: "none" }, security: { level: "none" }, ai: "deterministic", data: "none", size: "small" },
    diff_class: { surfaces: ["web", "server"], user_visible: true, regression: { level: "contained", features: ["inbox"] }, security: { level: "none" }, ai: "deterministic", data: "none", size: "small" },
    path_hits: [{ field: "security", path: "src/auth/token.py" }], comments: { started: 11, pr: 12 },
    item: { number: 42, title: "Badge colour", url: "https://github.com/o/duckterm/issues/42" },
    activity: [{ kind: "started", at, text: "Started run r2 (issue-to-merge)." }, { kind: "pr", at: at + 30 * 60_000, text: "Opened pull request o/duckterm#450." }] });
  openDetail({}, [att("spec")]);
  await mount();
  await openRow("Badge colour");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Why these gates" })); });
  const used = (field: string) => { const cells = screen.getByRole("row", { name: new RegExp(`^${field}`) }).querySelectorAll("td"); return cells[cells.length - 1]; };
  expect(used("surfaces")).toHaveTextContent("web, server");
  expect(used("surfaces")).toHaveClass("ap-higher");
  expect(used("regression")).toHaveTextContent("contained: inbox");
  expect(used("security")).toHaveTextContent("touches: path rule");
  expect(used("size")).not.toHaveClass("ap-higher");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: /Issue activity/ })); });
  expect(screen.getByRole("tab", { name: /Issue activity/ })).toHaveTextContent("Issue activity2");
  const items = Array.from(document.querySelectorAll(".ap-events li")).map(li => li.textContent);
  expect(items).toEqual([`${clockOf(at)}Autopilot commented: Started run r2 (issue-to-merge).`,
    `${clockOf(at + 30 * 60_000)}Autopilot commented: Opened pull request o/duckterm#450.`]);
  expect(screen.getAllByRole("link", { name: "Autopilot commented" })[1])
    .toHaveAttribute("href", "https://github.com/o/duckterm/issues/42#issuecomment-12");
});

it("who merges: handing to an agent picks one of the workspace's sessions that has an inbox", async () => {
  earnedAutopilot();
  overview.autopilots[0].workspace = "Team";
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), method = init?.method ?? "GET";
    sent.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const body = path === "/api/autopilot" || path.startsWith("/api/autopilot?workspace=") ? overview
      : path.startsWith("/api/autopilot/workspace?name=") ? workspaceFlows : path === "/folders" ? { folders: ["Team"] }
      : path === "/folders/Team/broadcast" ? { targets: [{ session_id: "9e0f", name: "release-dev", state: "idle", eligible: true, reason: null },
        { session_id: "a1b2", name: "loose-dev", state: "idle", eligible: false, reason: "not enrolled in a shared folder" }] }
      : path === "/api/autopilot/repositories" ? ["o/duckterm"] : {};
    return new Response(JSON.stringify(body), { status: 200 });
  });
  await openEditConfirm();
  fireEvent.click(screen.getByRole("radio", { name: /Hand it to an agent/ }));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  // auto-approve belongs to the autopilot merging; an agent merges by its own judgement
  expect(screen.queryByRole("checkbox", { name: "Auto-approve low-risk merges" })).toBeNull();
  expect(within(screen.getByLabelText("Agent")).queryByRole("option", { name: "loose-dev" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "9e0f" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(sent.find(r => r.method === "PATCH")?.body).toMatchObject({ merge_by: "agent", merge_agent: { key: "9e0f", name: "release-dev" } });
});

it("who merges: clearing the agent and saving asks for one instead of keeping the old agent", async () => {
  earnedAutopilot();
  Object.assign(overview.autopilots[0], { workspace: "Team", merge_by: "agent", merge_agent: { key: "9e0f", name: "release-dev" } });
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), method = init?.method ?? "GET";
    sent.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const body = path === "/api/autopilot" || path.startsWith("/api/autopilot?workspace=") ? overview
      : path.startsWith("/api/autopilot/workspace?name=") ? workspaceFlows : path === "/folders" ? { folders: ["Team"] }
      : path === "/folders/Team/broadcast" ? { targets: [{ session_id: "9e0f", name: "release-dev", state: "idle", eligible: true, reason: null }] }
      : path === "/api/autopilot/repositories" ? ["o/duckterm"] : {};
    return new Response(JSON.stringify(body), { status: 200 });
  });
  await openEditConfirm();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(screen.getByLabelText("Agent")).toHaveValue("9e0f");
  fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Save" })); });
  expect(screen.getByText("Choose the agent that merges the pull requests.")).toBeInTheDocument();
  expect(sent.some(r => r.method === "PATCH")).toBe(false);
});

it("Check repo fills the test command with the first command found and offers the others", async () => {
  earnedAutopilot();
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), method = init?.method ?? "GET";
    sent.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const body = path === "/api/autopilot" || path.startsWith("/api/autopilot?workspace=") ? overview
      : path.startsWith("/api/autopilot/workspace?name=") ? workspaceFlows : path === "/api/autopilot/check-repo"
      ? { candidates: [{ command: "python -m pytest -q", source: ".github/workflows/ci.yml" }, { command: "npm test", source: "package.json" }], note: "" }
      : path === "/folders" ? { folders: [] } : path === "/api/autopilot/repositories" ? ["o/duckterm"] : {};
    return new Response(JSON.stringify(body), { status: 200 });
  });
  await openEditConfirm();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Check repo" })); });
  expect(sent.find(r => r.path === "/api/autopilot/check-repo")?.body).toEqual({ repo: "o/duckterm" });
  expect(screen.getByLabelText("Test command")).toHaveValue("python -m pytest -q");
  fireEvent.click(screen.getByRole("radio", { name: /npm test/ }));
  expect(screen.getByLabelText("Test command")).toHaveValue("npm test");
});

it("the triage matrix rates risk, complexity, area and a DB migration, on the run and in the list", async () => {
  Object.assign(overview.runs[1], { classification: { surfaces: ["web", "server"], user_visible: true, regression: { level: "none" },
    security: { level: "none" }, ai: "deterministic", data: "schema", size: "medium" } });
  openDetail({}, [att("spec")]);
  await mount();
  const chips = Array.from(screen.getByRole("row", { name: /Badge colour/ }).querySelectorAll(".ap-chip")).map(c => c.textContent);
  expect(chips).toEqual(["high risk", "medium", "web", "server", "DB migration", "user visible"]);
  await openRow("Badge colour");
  const cells = Array.from(document.querySelectorAll(".ap-matrix div")).map(d => d.textContent);
  expect(cells).toEqual(["Riskhigh", "Complexitymedium", "Areafront and back end", "DB migrationyes"]);
});

it("an autopilot saved with three path boxes edits as one, and empty ones start from the defaults", async () => {
  earnedAutopilot();
  overview.defaults = { path_rules: ["*auth*"] };
  const legacy = { ...overview.autopilots[0], paths: undefined, rules: { security: ["src/auth/*"], data: ["db/*"], ai: [] } };
  overview.autopilots = [legacy];
  await openEditConfirm();
  expect(screen.getByLabelText("Path rules")).toHaveValue("src/auth/*\ndb/*");
  cleanup();
  overview.autopilots = [{ ...legacy, rules: { security: [], data: [], ai: [] } }];
  await openEditConfirm();
  expect(screen.getByLabelText("Path rules")).toHaveValue("*auth*");
});

it("Model calls lists each call with the step running at its time, and what a refused call was refused for", async () => {
  const timed = (step: string, from: number, to: number, harness: string | null = "claude-code") =>
    ({ ...att(step), started_at: from, finished_at: to, harness });
  openDetail({
    calls_total: 3,
    calls: [
      { ts: 1050, model: "claude-opus-5-5", allowed: true, status: 200, input: 1200, cache_read: 30000, output: 300, charged: 4500 },
      { ts: 1150, model: "gpt-5.5-codex", allowed: true, status: null, input: 10, cache_read: 0, output: 0, charged: 10 },
      { ts: 1160, allowed: false, why: "budget_exhausted" },
    ],
  }, [timed("build", 1000, 1100), timed("tests", 1100, 1100, null), timed("checks", 1100, 1200, null),
    timed("qa", 1100, 1200, "codex"), timed("security", 1100, 1200, "codex")]);
  await mount();
  await openRow("Badge colour");
  const tab = screen.getByRole("tab", { name: /Model calls/ });
  expect(tab).toHaveTextContent("Model calls3");
  await act(async () => { fireEvent.click(tab); });
  const rows = Array.from(document.querySelectorAll(".ap-table tbody tr")).map(tr =>
    Array.from(tr.querySelectorAll("td")).slice(1).map(td => td.textContent));
  expect(rows).toEqual([
    ["build", "claude-opus-5-5", "1,200", "30,000", "300", "4,500", "200"],
    ["qa ‖ security", "gpt-5.5-codex", "10", "0", "0", "10", "cut off"],
    ["qa ‖ security", "—", "", "", "", "", "refused: budget exhausted"],
  ]);
});

it("a run that ended at triage shows only tabs with something in them and opens on what triage said", async () => {
  openDetail({ trigger: "github-ci", state: "declined", outcome: "the runner timed out", spec: "The runner timed out, not the code.",
    spec_class: undefined, changes: { files: [], patch: "", cut: false } }, [att("triage")]);
  await mount();
  await openRow("Badge colour");
  expect(screen.getAllByRole("tab").map(t => t.textContent)).toEqual(["Steps1", "Cause", "Model calls", "Failure"]);
  expect(screen.getByRole("tab", { name: "Cause" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("The runner timed out, not the code.")).toBeInTheDocument();
});

it("Changes appears once the run has changed files", async () => {
  openDetail({ state: "running", changes: { files: [], patch: "", cut: false } }, [att("spec")]);
  await mount();
  await openRow("Badge colour");
  expect(screen.queryByRole("tab", { name: /Changes/ })).toBeNull();
  expect(screen.getByRole("tab", { name: /Steps/ })).toHaveAttribute("aria-selected", "true");
});

it("an ended run with no saved calls says older runs did not keep them", async () => {
  openDetail({}, [att("spec")]);
  await mount();
  await openRow("Badge colour");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Model calls" })); });
  expect(screen.getByText("No model calls were saved for this run. Older runs did not keep them.")).toBeInTheDocument();
});

it("the Sandbox tab shows its isolation settings and each sandbox the run had", async () => {
  const at = new Date(2026, 11, 2, 9, 0).getTime();
  openDetail({
    sandbox_spec: { image: "duckterm/autopilot-base:dev", cpus: "4", memory: "8g", pids: 4096 },
    sandboxes: [{ name: "sb-r2", runtime: "runc", started_at: at, ended_at: at + 120_000 },
      { name: "sb-r2", runtime: "runc", started_at: at + 600_000, ended_at: at + 900_000 }],
  }, [att("spec")]);
  await mount();
  await openRow("Badge colour");
  await act(async () => { fireEvent.click(screen.getByRole("tab", { name: "Sandbox" })); });
  expect(screen.getByText(/^runc: Docker Desktop has no gVisor/)).toBeInTheDocument();
  expect(screen.getByText("4 CPU · 8 GB memory · 4,096 processes")).toBeInTheDocument();
  const items = Array.from(document.querySelectorAll(".ap-events li"));
  expect(items.map(li => li.querySelector("span")!.textContent)).toEqual([clockOf(at), clockOf(at + 600_000)]);
  expect(items[1]).toHaveTextContent("sb-r2 started, removed after");
});

it("the CI step lists each check with its result, linked to GitHub", async () => {
  Object.assign(overview.runs[1], { state: "running", stage: "ci", plan: ISSUE_PLAN, ci_head: "abc1234def",
    stages: [{ stage: "pr", at: Date.now() - 60_000 }, { stage: "ci", at: Date.now() - 30_000 }],
    ci_checks: [{ name: "python", state: "success", url: "https://github.com/o/duckterm/runs/1" },
      { name: "web", state: "failure", url: "https://github.com/o/duckterm/runs/2" }, { name: "browser", state: "in_progress", url: "" },
      { name: "status", state: "success", url: "javascript:alert(1)" }] });
  openDetail({}, ["triage", "spec", "spec-policy", "build", "tests", "checks", "verdict"].map(s => att(s)));
  await mount();
  await openRow("Badge colour");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: /wait for CI/ })); });
  const table = document.querySelector(".ap-checks table")!;
  const rows = Array.from(table.querySelectorAll("tbody tr")).map(tr => Array.from(tr.querySelectorAll("td")).map(td => td.textContent));
  expect(rows).toEqual([["python", "success"], ["web", "failure"], ["browser", "in progress"], ["status", "success"]]);
  expect(within(table as HTMLElement).getByRole("link", { name: "web" })).toHaveAttribute("href", "https://github.com/o/duckterm/runs/2");
  // a commit status's target_url is whatever its poster set: only https links
  expect(within(table as HTMLElement).queryByRole("link", { name: "status" })).toBeNull();
  expect(table.querySelectorAll("td")[3]).toHaveClass("ap-check-bad");
});

it("Open in a terminal warns that agents wrote the code, then starts a shell in an ended run's clone; a live run has no button", async () => {
  const opened = vi.fn();
  let state: AutopilotRunDetail["state"] = "succeeded";
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), method = init?.method ?? "GET";
    sent.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const body = path === "/api/autopilot/runs/r2" ? { ...detail("r2"), state, clone_path: "/Users/o/.duckterm/autopilot/runs/r2/repo" }
      : path === "/sessions/launch" ? { session_key: "s-77" } : path === "/api/autopilot/hand-runs" ? [] : overview;
    return new Response(JSON.stringify(body), { status: 200 });
  });
  render(<AutopilotPage onOpenTerminal={opened} />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  await openRow("Badge colour");
  fireEvent.click(screen.getByRole("button", { name: "Open in a terminal" }));
  expect(screen.getByText(/An agent wrote this code, and the shell runs outside the sandbox/)).toBeVisible();
  expect(sent.some(r => r.path === "/sessions/launch")).toBe(false);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Open shell" })); });
  expect(sent.find(r => r.path === "/sessions/launch")?.body).toEqual({
    command: "zsh", runtime: "generic", cwd: "/Users/o/.duckterm/autopilot/runs/r2/repo", name: "run r2", in_terminal: false });
  expect(opened).toHaveBeenCalledWith("s-77");
  cleanup();
  state = "running";
  render(<AutopilotPage onOpenTerminal={opened} />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  await openRow("Badge colour");
  expect(screen.queryByRole("button", { name: "Open in a terminal" })).toBeNull();
});
