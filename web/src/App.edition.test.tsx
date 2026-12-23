import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { SessionView, viewFromPersisted } from "./types";
import { CODE, CORE_ONLY, FULL, LITE } from "./test/editions";
import { DEVELOPMENT } from "./test/editionFeatures";

const probe = vi.hoisted(() => ({
  connected: true, sessions: [] as SessionView[], tree: {} as Record<string, unknown>, edition: null as unknown, requests: [] as string[],
}));
vi.mock("./useEventStream", () => ({ useEventStream: () => ({ sessions: probe.sessions, connected: probe.connected, loadedHosts: ["local"], removeSessions: vi.fn(), patchSession: vi.fn() }) }));
vi.mock("./useFolders", () => ({ useFolders: () => ({ folders: ["Team"], refreshFolders: vi.fn() }) }));
vi.mock("./Terminal", () => ({ Terminal: () => <input aria-label="Terminal input" /> }));
vi.mock("./SessionShell", () => ({ SessionShell: () => null }));
vi.mock("./Connectors", () => ({ Connectors: () => null }));
vi.mock("./ContextPanel", () => ({ ContextPanel: () => null }));
vi.mock("./AgentTree", () => ({ AgentTree: (props: Record<string, unknown>) => { probe.tree = props; return null; } }));

const ADVANCED = [/^\/relay/, /^\/session-inbox-counts/, /^\/agents-md/, /\/checkpoints/, /\/artifacts/, /\/prs/, /^\/connectors/, /^\/oracle/, /^\/layouts/, /^\/tasks/, /^\/control-tower/, /\/files\b/];
const LITE_UNAVAILABLE = [/^\/relay/, /^\/oracle/, /^\/agents-md/, /\/prs\b/, /^\/connectors/, /\/files\b/, /\/file-content\b/, /\/folders\/.+\/chat/, /^\/fleet\/ask/];

beforeEach(() => {
  probe.requests = []; probe.connected = true;
  probe.sessions = [{ ...viewFromPersisted({ session_key: "one", name: "one", state: "idle", started_at: 1, updated_at: 1, event_count: 1, cwd: "/work" } as never), ptyOwned: true }];
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const path = String(input);
    probe.requests.push(path);
    const body = path === "/edition" ? probe.edition
      : path.startsWith("/session-inbox-counts") ? { counts: {} }
      : path === "/relay/count" ? { open: 0 }
      : path === "/api/autopilot/summary" ? { available: true, active: 3, waiting_gate: 2, done_today: 0, merged_today: 0, failed_today: 0, tokens_today: 0 }
      : path === "/api/autopilot/hand-runs" ? []
      : path === "/api/autopilot" ? { flows: [], triggers: {}, autopilots: [], runs: [], summary: { available: true, active: 3, waiting_gate: 2, done_today: 0, merged_today: 0, failed_today: 0, tokens_today: 0 }, problems: [] }
      : path === "/relay" ? { notes: [], rules: [], open: 0 }
      : path === "/control-tower" ? { tokens: { days: 7, by_agent: {} }, mail: { sent: 0, answered: 0, nudges: 0 }, backup: {}, remote: { available: false, count: 0 } }
      : path.startsWith("/layouts/") ? { revision: "default", instances: [] }
      : path === "/fleet/pulse" || path === "/home/pulse" ? { events: [] }
      : path === "/fleet/mail" ? { messages: [] }
      : path.startsWith("/analytics/tokens") ? { version: 1, timezone: "UTC", days: 7, today: "2026-11-27", earliest_day: null, rows: [], options: { agents: [], folders: [], sessions: [] } }
      : path === "/tasks" ? { tasks: [] }
      : path.includes("/files?") ? { available: true, root: "/work", path: ".", entries: [], artifacts: [], next_cursor: null }
      : path.endsWith("/artifacts") ? { artifacts: [] }
      : path.endsWith("/stats") ? { folder: "Team", updated_at: 1, sessions: { busy: 0, idle: 1, waiting: 0 }, waiting: [], periods: { "1": { tokens: 0, sent: 0, answered: 0 } }, artifacts: { by_kind: {}, available: 0, removed: 0 } }
      : path.includes("/folder-interactions") || path.endsWith("/chat") ? { messages: [], next_cursor: null }
      : { pins: [], open: false, requests: [] };
    return new Response(JSON.stringify(body ?? { error: "Unavailable" }), { status: body ? 200 : 503 });
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); localStorage.clear(); });

async function mount(features: string[] | null, id: "lite" | "code" | "full" = "full") {
  probe.edition = features && { id, features };
  render(<App />);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
}
const tab = (name: string) => screen.queryByRole("button", { name: new RegExp(`^${name}(?:$| [0-9])`) });

it("A reduced profile exposes continuity without coding or Oracle requests", async () => {
  await mount(CORE_ONLY, "lite");
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 3100)); });
  for (const name of ["Terminal", "Messages", "Timeline", "Inbox", "Artifacts", "Overview", "AGENTS.md"]) expect(tab(name)).toBeInTheDocument();
  for (const name of ["Code explorer", "PRs", "Oracle"]) expect(tab(name)).not.toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "Connectors" })).not.toBeInTheDocument();
  expect(probe.tree.onOpenInbox).toBeTypeOf("function");
  expect(probe.tree.onOpenFolder).toBeTypeOf("function");
  expect(probe.tree.onOpenFolderInbox).toBeTypeOf("function");
  expect(probe.requests).toContain("/edition");
  expect(probe.requests).toContain("/session-inbox-counts");
  await act(async () => { fireEvent.click(tab("Artifacts")!); });
  expect(await screen.findByRole("region", { name: "Session artifacts" })).toBeVisible();
  expect(screen.queryByRole("region", { name: "Code explorer" })).toBeNull();
  expect(probe.requests).toContain("/sessions/one/artifacts");
  await act(async () => { (probe.tree.onOpenFolder as (folder: string) => void)("Team"); });
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("tab", { name: "Chat" })).toBeNull();
  expect(screen.getByRole("complementary", { name: "Workspace overview" })).toBeVisible();
  expect(probe.requests.filter(path => LITE_UNAVAILABLE.some(pattern => pattern.test(path)))).toEqual([]);
}, 10_000);

it.each([["lite", LITE], ["code", CODE]] as const)("%s offers coding without Oracle", async (id, features) => {
  await mount(features, id);
  for (const name of ["Terminal", "Messages", "Timeline", "Inbox", "Code explorer", "Artifacts", "Overview", "PRs", "AGENTS.md"]) expect(tab(name)).toBeInTheDocument();
  expect(tab("Oracle")).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Connectors" })).toBeInTheDocument();
  await act(async () => { fireEvent.click(tab("Artifacts")!); });
  expect(await screen.findByRole("region", { name: "Session artifacts" })).toBeVisible();
  expect(screen.getByLabelText("Artifact format")).toBeVisible();
  await act(async () => { fireEvent.click(tab("Code explorer")!); });
  expect(await screen.findByRole("region", { name: "Code explorer" })).toBeVisible();
  expect(screen.getByRole("textbox", { name: "Filter loaded files" })).toBeVisible();
  expect(probe.requests.some(path => path.startsWith("/sessions/one/files?"))).toBe(true);
  expect(probe.requests.filter(path => /^\/relay|^\/oracle/.test(path))).toEqual([]);
});

it("Full keeps every view, including pull request review", async () => {
  await mount(FULL);
  for (const name of ["Terminal", "Messages", "Timeline", "Inbox", "Artifacts", "Fleet monitor", "AGENTS.md", "PRs"]) expect(tab(name)).toBeInTheDocument();
  expect(probe.requests).toContain("/relay/count");
});

it("keeps only the core when the edition is unavailable, rather than assuming Full", async () => {
  await mount(null);
  expect(probe.requests).toContain("/edition");
  expect(tab("Terminal")).toBeInTheDocument();
  for (const name of ["Timeline", "Inbox", "Artifacts", "Oracle", "Overview"]) expect(tab(name)).not.toBeInTheDocument();
  expect(probe.tree.onOpenFolder).toBeUndefined();
  expect(probe.tree.onOpenFolderInbox).toBeUndefined();
  expect(await screen.findByText(/Feature list unavailable/)).toBeInTheDocument();
  expect(probe.requests.filter(path => ADVANCED.some(pattern => pattern.test(path)))).toEqual([]);
});

it("returns to a remembered advanced view when the edition provides it again", async () => {
  localStorage.setItem("rd.contextView", "connectors");
  await mount(CORE_ONLY, "lite");
  expect(screen.getByRole("tab", { name: "Session" })).toHaveAttribute("aria-selected", "true");
  cleanup();
  await mount(CODE, "code");
  expect(screen.getByRole("tab", { name: "Connectors" })).toHaveAttribute("aria-selected", "true");
});

it("rereads the edition when the server connection comes back", async () => {
  await mount(FULL);
  expect(tab("Fleet monitor")).toBeInTheDocument();
  probe.connected = false;
  render(<App />, { container: document.body.firstElementChild as HTMLElement });
  probe.edition = { id: "code", features: CODE };
  probe.connected = true;
  render(<App />, { container: document.body.firstElementChild as HTMLElement });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
  expect(tab("Fleet monitor")).not.toBeInTheDocument();
  expect(tab("Artifacts")).toBeInTheDocument();
  expect(tab("Overview")).toBeInTheDocument();
});

it.each([["lite", LITE], ["code", CODE]] as const)("%s Overview preserves the mounted terminal and makes no Oracle requests", async (id, features) => {
  await mount([...features], id);
  const terminal = screen.getByLabelText("Terminal input");
  fireEvent.change(terminal, { target: { value: "keep this draft" } });
  await act(async () => { fireEvent.click(tab("Overview")!); });
  expect(screen.getByRole("heading", { name: /Control tower/ })).toBeVisible();
  expect(screen.queryByLabelText("Message Oracle")).toBeNull();
  expect(screen.getByLabelText("Terminal input")).toBe(terminal);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "← Sessions" })); });
  expect(screen.getByLabelText("Terminal input")).toBe(terminal);
  expect(terminal).toHaveValue("keep this draft");
  expect(probe.requests.filter(path => /^\/relay|^\/oracle|^\/fleet\/ask/.test(path))).toEqual([]);
});

it("returns to the mounted terminal when a selected folder loses its overview capability", async () => {
  await mount(LITE, "lite");
  const terminal = screen.getByLabelText("Terminal input");
  await act(async () => { (probe.tree.onOpenFolder as (folder: string) => void)("Team"); });
  expect(screen.getByRole("region", { name: "Workspace Team" })).toBeVisible();
  probe.edition = null;
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(screen.queryByRole("region", { name: "Workspace Team" })).toBeNull();
  expect(screen.getByLabelText("Terminal input")).toBe(terminal);
  expect(terminal).toBeVisible();
});

it("Full Oracle keeps the live sidebar usable and terminals mounted underneath", async () => {
  await mount(FULL);
  // The dashboard opens on Home, which covers the sidebar; leave it first.
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Home" })); });
  const terminal = screen.getByLabelText("Terminal input");
  fireEvent.change(terminal, { target: { value: "keep the terminal draft" } });
  const expansion = probe.tree.expansion as { folders: [Set<string>, (folders: Set<string>) => void] };
  await act(async () => { expansion.folders[1](new Set(["Team"])); });
  const row = screen.getByRole("button", { name: "Oracle main chat" });
  expect(row).toHaveTextContent("All workspaces");
  expect(row.querySelector("img")?.getAttribute("src")).toContain("duckmark.svg");
  await act(async () => { fireEvent.click(row); });
  expect(row).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("heading", { name: /Fleet monitor/ })).toBeVisible();
  expect(row.closest("[inert]")).toBeNull();
  expect(terminal.closest("[inert]")).not.toBeNull();
  expect(screen.getByLabelText("Terminal input")).toBe(terminal);
  expect(probe.tree.selectedKey).toBeNull();
  expect(probe.tree.selectedFolder).toBeNull();
  expect((probe.tree.expansion as typeof expansion).folders[0]).toEqual(new Set(["Team"]));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Collapse Agents panel" })); });
  expect(row.closest(".rd-agents")).toHaveClass("rd-side-collapsed");
  expect(screen.getByLabelText("Terminal input")).toBe(terminal);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Show Agents panel" })); });
  await act(async () => { (probe.tree.onOpen as (key: string) => void)("one"); });
  expect(row).toHaveAttribute("aria-pressed", "false");
  expect(screen.queryByRole("heading", { name: /Fleet monitor/ })).toBeNull();
  expect(terminal.closest("[inert]")).toBeNull();
  expect(screen.getByLabelText("Terminal input")).toBe(terminal);
  expect(terminal).toHaveValue("keep the terminal draft");
});

it("Full Oracle and folder navigation preserve folder state and block the covered folder", async () => {
  await mount(FULL);
  await act(async () => { (probe.tree.onOpenFolder as (folder: string) => void)("Team"); });
  const folder = screen.getByRole("region", { name: "Workspace Team" });
  await act(async () => { fireEvent.click(tab("Fleet monitor")!); });
  expect(folder.closest("[inert]")).not.toBeNull();
  expect(screen.getByRole("button", { name: "Oracle main chat" })).toHaveAttribute("aria-pressed", "true");
  await act(async () => { (probe.tree.onOpenFolder as (folder: string) => void)("Team"); });
  expect(screen.getByRole("region", { name: "Workspace Team" })).toBe(folder);
  expect(folder.closest("[inert]")).toBeNull();
  expect(screen.queryByRole("heading", { name: /Fleet monitor/ })).toBeNull();
});

it.each([["lite", LITE], ["code", CODE], ["full", FULL.filter(feature => feature !== "oracle")]] as const)("%s without Oracle has no sidebar entry or Oracle requests", async (id, features) => {
  await mount([...features], id);
  expect(screen.queryByRole("button", { name: "Oracle main chat" })).toBeNull();
  await act(async () => { fireEvent.click(tab("Overview")!); });
  expect(screen.queryByRole("button", { name: "Oracle main chat" })).toBeNull();
  expect(probe.requests.filter(path => /^\/relay|^\/oracle|^\/fleet\/ask/.test(path))).toEqual([]);
});


it("MetaHarnesses appears in Settings only when the instance has the development flag", async () => {
  await mount(FULL);
  fireEvent.click(screen.getByRole("button", { name: /^Settings/ }));
  expect(screen.queryByRole("button", { name: /^MetaHarnesses/ })).toBeNull();
  cleanup();
  await mount([...FULL, ...DEVELOPMENT]);
  fireEvent.click(screen.getByRole("button", { name: /^Settings/ }));
  expect(screen.getAllByRole("button", { name: /^MetaHarnesses/ })).toHaveLength(1);
});

it("Autopilot sits above Oracle in the sidebar only with its flag, and opens its page", async () => {
  await mount([...FULL, "autopilot"]);
  const autopilot = screen.getByRole("button", { name: "Autopilot" });
  const oracle = screen.getByRole("button", { name: "Oracle main chat" });
  expect(autopilot.compareDocumentPosition(oracle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(autopilot).toHaveTextContent("3 running");
  expect(within(autopilot).getByLabelText("2 need you")).toHaveTextContent("2");
  await act(async () => { fireEvent.click(autopilot); });
  expect(autopilot).toHaveAttribute("aria-pressed", "true");
  expect(oracle).toHaveAttribute("aria-pressed", "false");
  expect(await screen.findByRole("heading", { name: "Autopilot" })).toBeVisible();
  await act(async () => { fireEvent.click(oracle); });
  expect(screen.getByRole("heading", { name: /Fleet monitor/ })).toBeVisible();
  expect(autopilot).toHaveAttribute("aria-pressed", "false");
});

it("without the autopilot flag there is no Autopilot row and no autopilot request", async () => {
  await mount(FULL);
  expect(screen.queryByRole("button", { name: "Autopilot" })).toBeNull();
  expect(probe.requests.filter(path => path.startsWith("/api/autopilot"))).toEqual([]);
});

it("Support sits below Oracle and Autopilot in Full, and opens its chat", async () => {
  await mount([...FULL, "autopilot"]);
  const rows = ["Autopilot", "Oracle main chat", "Support"].map(name => screen.getByRole("button", { name }));
  expect(rows[0].compareDocumentPosition(rows[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(rows[1].compareDocumentPosition(rows[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await act(async () => { fireEvent.click(rows[2]); });
  expect(rows[2]).toHaveAttribute("aria-pressed", "true");
  expect(rows[1]).toHaveAttribute("aria-pressed", "false");
  expect(await screen.findByRole("textbox", { name: "Message Support" })).toBeVisible();
  expect(probe.requests).toContain("/support/chat");
});

it("requires both the Full edition and Oracle capability", async () => {
  await mount(FULL, "code");
  expect(screen.queryByRole("button", { name: "Oracle main chat" })).not.toBeInTheDocument();
  cleanup();
  await mount(CODE, "full");
  expect(screen.queryByRole("button", { name: "Oracle main chat" })).not.toBeInTheDocument();
});
