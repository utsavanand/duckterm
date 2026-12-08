import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { SessionView, viewFromPersisted } from "./types";
import { FULL } from "./test/editions";

// The stream hands App its sessions; a team's new sessions arrive ungrouped
// and the server sets their group after they are already in the sidebar.
const probe = vi.hoisted(() => ({
  tree: {} as Record<string, unknown>,
  push: (() => {}) as (sessions: SessionView[]) => void,
}));
vi.mock("./useEventStream", async () => {
  const { useState } = await vi.importActual<typeof import("react")>("react");
  return {
    useEventStream: () => {
      const [list, setList] = useState<SessionView[]>([]);
      probe.push = (sessions) => setList((current) => [...current, ...sessions]);
      return {
        sessions: list, connected: true, loadedHosts: ["local"], removeSessions: vi.fn(),
        patchSession: (key: string, fields: Partial<SessionView>) => setList((current) => current.map((s) => (s.key === key ? { ...s, ...fields } : s))),
      };
    },
  };
});
vi.mock("./useFolders", () => ({ useFolders: () => ({ folders: [], refreshFolders: vi.fn() }) }));
vi.mock("./Terminal", () => ({ Terminal: () => null }));
vi.mock("./SessionShell", () => ({ SessionShell: () => null }));
vi.mock("./Connectors", () => ({ Connectors: () => null }));
vi.mock("./ContextPanel", () => ({ ContextPanel: () => null }));
vi.mock("./AgentTree", () => ({ AgentTree: (props: Record<string, unknown>) => { probe.tree = props; return null; } }));

const session = (key: string, cwd: string): SessionView =>
  ({ ...viewFromPersisted({ session_key: key, name: key, state: "idle", started_at: 1, updated_at: 1, event_count: 1, cwd } as never), ptyOwned: true });
const roles = { dev: { purpose: "Builds", skills: ["raise-pr"] }, reviewer: { purpose: "Reviews", skills: ["review-diff"] } };
const catalog = {
  kits: [{ name: "sample-kit", path: "/kits/sample-kit", procedures: [{ name: "feature-squad", description: "", template: "teams/feature-squad.toml", roles, rules: [] }],
    installed_in: [{ workspace: "repo", project: "/ws/repo", version: "0.1.0", harnesses: ["claude-code"], installed_at: 1, trusted: true, verify: { ok: true, missing: [], drifted: [] } }] }],
  workspaces: [], harnesses: ["claude-code"], harnesses_present: { "claude-code": true },
};

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const path = String(input);
    let body: unknown;
    if (path === "/edition") body = { id: "full", features: [...FULL, "skill_kits"] };
    else if (path === "/kits/catalog") body = catalog;
    else if (path === "/harness-preferences") body = { default_harness: null, present: ["claude-code"], effective: "claude-code" };
    else if (path === "/kits/team") {
      // the roles' SessionStart events reach the sidebar before the answer does
      probe.push([session("k-dev", "/ws/repo"), session("k-reviewer", "/ws/repo")]);
      const sessions = [{ role: "dev", session_key: "k-dev" }, { role: "reviewer", session_key: "k-reviewer" }];
      body = { team: { folder: "feature-squad", team: "feature-squad", description: "", kit: "sample-kit", kit_version: "0.1.0", project: "/ws/repo", roles, rules: [], created_at: 1, harness: "claude-code", sessions }, sessions, failed: [], harness: "claude-code" };
    } else if (path.startsWith("/session-inbox-counts")) body = { counts: {} };
    else if (path === "/relay/count") body = { open: 0 };
    else if (path === "/relay") body = { notes: [], rules: [], open: 0 };
    else if (path.startsWith("/layouts/")) body = { revision: "default", instances: [] };
    else body = { pins: [], open: false, requests: [], flows: [], tasks: [], messages: [] };
    return new Response(JSON.stringify(body), { status: 200 });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear(); });

it("shows a new team's sessions under their workspace in the sidebar without a reload", async () => {
  render(<App />);
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  fireEvent.click(screen.getByRole("button", { name: /^New/ }));
  fireEvent.click(screen.getByRole("button", { name: "New team" }));
  expect(await screen.findByLabelText("Folder the team works in")).toHaveValue("/ws/repo");
  fireEvent.click(await screen.findByRole("button", { name: "Create team · 2 sessions" }));
  await waitFor(() => expect((probe.tree.sessions as SessionView[]).map((s) => s.key)).toEqual(["k-dev", "k-reviewer"]));
  await waitFor(() => expect((probe.tree.sessions as SessionView[]).map((s) => s.group)).toEqual(["feature-squad", "feature-squad"]));
  expect(screen.queryByRole("dialog", { name: "New team" })).toBeNull();
  expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url) === "/sessions").length).toBe(0); // nothing refetched: the patch alone grouped them
});
