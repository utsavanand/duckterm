import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { readOwnedState } from "./run-state";
import { join } from "node:path";

// Backend cross-check helpers: talk to the same `duckterm serve` the UI does,
// so a test can verify a click actually changed server state (not just the DOM).

function state(): { home: string; port: string } {
  return readOwnedState();
}

export function base(): string {
  return `http://127.0.0.1:${state().port}`;
}

export function ownerToken(): string {
  return readFileSync(join(state().home, "token"), "utf8").trim();
}

// Every owner route needs the token, reads included.
export async function api(path: string, init?: RequestInit): Promise<Response> {
  return fetch(`${base()}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-Duckterm-Token": ownerToken(),
      ...(init?.headers || {}),
    },
  });
}

// Authenticated POST (sends the install token the real dashboard sends), for
// cross-checking what a control endpoint returns. Returns status + parsed body.
export async function apiPatch(
  path: string,
  body: Record<string, unknown> = {},
): Promise<{ status: number; body: Record<string, unknown> }> {
  const res = await api(path, { method: "PATCH", body: JSON.stringify(body) });
  return { status: res.status, body: await res.json().catch(() => ({})) };
}

export async function apiPost(
  path: string,
  body: Record<string, unknown> = {},
): Promise<{ status: number; body: Record<string, unknown> }> {
  const res = await api(path, { method: "POST", body: JSON.stringify(body) });
  return { status: res.status, body: await res.json().catch(() => ({})) };
}

export interface SessionRow {
  session_key: string;
  name?: string | null;
  state: string;
  runtime?: string | null;
  launched?: number | null;
}

export async function sessions(): Promise<SessionRow[]> {
  const res = await api("/sessions");
  return (await res.json()).sessions;
}

export async function findSession(
  predicate: (s: SessionRow) => boolean,
): Promise<SessionRow | undefined> {
  return (await sessions()).find(predicate);
}

// Events from supervised fixture processes must carry the current launch identity.
export async function fixtureHookIdentity(key: string): Promise<{ session_id?: string; launch_generation?: string }> {
  // This is fixture setup, not dashboard data. Read only this run's owned
  // database and flagged test session; /sessions omits private restart context.
  const control = JSON.parse(execFileSync("python3", ["-c", `
import sqlite3, sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True) as conn:
    row = conn.execute("SELECT restart_json FROM sessions WHERE session_key=? AND test=1", (sys.argv[2],)).fetchone()
    if row is None:
        raise RuntimeError("Missing flagged fixture session")
    print(row[0] or "{}")
`, join(state().home, "db.sqlite"), key], { encoding: "utf8" }));
  return { session_id: control.native_binding?.native_id,
    launch_generation: control.native_binding?.generation ?? control.hook_connection?.generation };
}

// Post a raw event for a session (e.g. UserPromptSubmit, PreToolUse) so a
// checkpoint has real prompts/commands to capture. Flagged test=1 so the
// session never counts as real data (the e2e server uses a throwaway home too).
export async function postEvent(event: Record<string, unknown>): Promise<void> {
  await api("/events", {
    method: "POST",
    body: JSON.stringify({ test: true, ...event }),
  });
}

// Seed a watched session straight through the events API (no terminal/agent) so
// fork/stop/delete have a real row to act on. Returns the key.
export async function seedSession(
  key: string,
  fields: Record<string, unknown> = {},
): Promise<string> {
  await postEvent({
    event_type: "SessionStart",
    session_key: key,
    cwd: "/tmp/e2e",
    runtime: "claude-code",
    ...fields,
  });
  // SessionStart doesn't set the display name or group; PATCH them like the
  // dashboard does.
  if (fields.name || fields.group) {
    await api(`/sessions/${key}`, {
      method: "PATCH",
      body: JSON.stringify({ name: fields.name, group: fields.group }),
    });
  }
  return key;
}

export interface Checkpoint {
  summary_update?: { state: string; reason?: string | null };
  id: string;
  label: string;
  summary: string;
  record: {
    prompts: string[];
    commands: string[];
    tools: { tool: string; count: number }[];
    event_count: number;
  };
}

export async function checkpoints(key: string): Promise<Checkpoint[]> {
  const res = await api(`/sessions/${key}/checkpoints`);
  return (await res.json()).checkpoints;
}

export async function apiDelete(path: string): Promise<void> {
  const res = await api(path, { method: "DELETE" });
  if (!res.ok && res.status !== 404) throw new Error(`Cleanup failed for ${path}: ${res.status} ${await res.text()}`);
}

export async function expandFolder(page: Page, path: string) {
  const parts = path.split("/");
  for (let i = 0; i < parts.length; i++) {
    const name = parts.slice(0, i + 1).join("/");
    // The header exists even when workspace collaboration is disabled.
    const head = workspaceHeader(page, `${name}`);
    const caret = head.locator(".rd-group-caret");
    await expect(caret).toBeVisible();
    if (await caret.textContent() === "▸") await caret.click();
    await expect(caret).toHaveText("▾");
  }
}

export async function archiveRequests(): Promise<{ session_key: string; status: string; error?: string }[]> {
  const res = await api("/archive-requests");
  if (!res.ok) throw new Error(`Archive state failed: ${res.status} ${await res.text()}`);
  return (await res.json()).requests;
}

// Open the selected row's real context menu; it never changes the terminal selection.
export async function sessionMenu(page: Page) {
  const menu = page.getByRole("menu", { name: /^Actions for / });
  if (!(await menu.isVisible())) await page.locator(".rd-row.selected").click({ button: "right" });
  await expect(menu).toBeVisible();
  return menu;
}

type Edition = "lite" | "code" | "full";
// The test server's edition: Full unless RD_TEST_EDITION starts it as another.
export const SERVER_EDITION = (process.env.RD_TEST_EDITION ?? "full") as Edition;

// With RD_TEST_EDITION the real server enforces its edition and specs for other
// editions skip. Without it, the edition is described to the dashboard only,
// which checks the UI but not the server's own refusals.
export async function forEdition(page: Page, id: Edition, features: string[]) {
  if (process.env.RD_TEST_EDITION) { test.skip(SERVER_EDITION !== id, `needs a ${id} server`); return; }
  await page.route("**/edition", route => route.request().method() === "GET"
    ? route.fulfill({ json: { id, features } }) : route.fallback());
}

export function workspaceHeader(page: Page, path: string) {
  return page.locator(`[data-session-drop-group=${JSON.stringify(path)}]`);
}

export async function workspaceAction(page: Page, path: string, action: string) {
  const header = workspaceHeader(page, path);
  await header.locator(".rd-group-name").focus();
  await header.getByRole("button", { name: `Actions for ${path}`, exact: true }).click();
  await page.getByRole("menu", { name: `Actions for ${path}`, exact: true }).getByRole("menuitem", { name: action, exact: true }).click();
}
