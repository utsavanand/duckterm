import { expect, test, type Page } from "@playwright/test";
import { mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { apiDelete, apiPatch, apiPost, base, expandFolder, forEdition, seedSession, sessionMenu } from "./helpers";
import { CODE, FULL, LITE } from "../src/test/editionFeatures";

// An unavailable description enables none of these optional requests.
const ADVANCED = [/\/relay/, /\/session-inbox-counts/, /\/agents-md/, /\/checkpoints?\b/, /\/artifacts/, /\/prs\b/, /\/connectors/,
  /\/oracle/, /\/layouts/, /\/tasks/, /\/timeline/, /\/digest/, /\/diff\b/, /\/branches/, /\/folders\/.+\/(chat|stats)/, /\/folder-interactions/, /\/control-tower/, /\/files\b/];
// The shared factual widget layout is /layouts/oracle; only Oracle API routes
// are forbidden in passive editions.
const LITE_UNAVAILABLE = [/^\/relay/, /^\/oracle/, /\/agents-md/, /\/prs\b/, /\/connectors/, /\/diff\b/, /\/files\b/, /\/file-content\b/, /\/folders\/.+\/chat/, /\/fleet\/ask/];

function recordRequests(page: Page): string[] {
  const paths: string[] = [];
  page.on("request", request => { if (request.url().startsWith(base())) paths.push(new URL(request.url()).pathname); });
  return paths;
}

async function withSession(name: string, run: (folder: string, cwd: string) => Promise<void>) {
  const cwd = realpathSync(mkdtempSync(join(tmpdir(), "duckterm-edition-")));
  writeFileSync(join(cwd, "notes.txt"), "EDITION_FILE\n");
  const folder = `Edition probes ${Date.now()}`;
  const launched = await apiPost("/sessions/launch", { command: "sh -c 'echo EDITION_AGENT; exec cat'", cwd, runtime: "generic", name, in_terminal: false, test: true });
  expect(launched.status).toBe(200);
  const key = String(launched.body.session_key);
  try {
    await apiPatch(`/sessions/${key}`, { group: folder });
    await run(folder, cwd);
  } finally {
    await apiDelete(`/sessions/${key}`);
    await apiDelete(`/folders/${encodeURIComponent(folder)}`);
    rmSync(cwd, { recursive: true, force: true });
  }
}

async function open(page: Page, folder: string, name: string) {
  await page.goto(base());
  await expandFolder(page, folder);
  await page.locator(".rd-row-name", { hasText: name }).click();
  await expect(page.locator(".rd-terminal-slot:visible .xterm-rows")).toContainText("EDITION_AGENT");
}

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
});

test("Lite runs continuity, saved artifacts and factual overviews without coding or Oracle requests", async ({ page }) => {
  await forEdition(page, "lite", LITE);
  const requests = recordRequests(page);
  await withSession("lite-agent", async folder => {
    await open(page, folder, "lite-agent");
    const views = page.locator(".rd-view-toggle");
    // The e2e server runs with every development flag on, so the flagged Flows tab shows in Lite too.
    const buttons = views.locator("button:not(.rd-session-back)");
    await expect(buttons).toHaveCount(7);
    for (const [index, name] of ["Terminal", "Messages", "Timeline", /^Inbox/, "Artifacts", "Flows", /Shell/].entries()) {
      await expect(buttons.nth(index)).toHaveAccessibleName(name);
    }
    await expect(page.getByRole("button", { name: "Oracle", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "AGENTS.md", exact: true })).toBeVisible();
    await expect(page.getByRole("tab", { name: "Connectors" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: `View interactions in ${folder}` })).toBeVisible();

    // Core flows: the shell, messages, the session menu and folder controls.
    await page.locator("#rd-shell-toggle button").click();
    await expect(page.getByRole("region", { name: "Session shell" })).toBeVisible();
    await views.getByRole("button", { name: "Messages" }).click();
    await views.getByRole("button", { name: "Terminal" }).click();
    const menu = await sessionMenu(page);
    await expect(menu.getByRole("menuitem", { name: "Rename" })).toBeVisible();
    for (const name of ["Checkpoint", "Merge with agent"]) await expect(menu.getByRole("menuitem", { name })).toBeVisible();
    for (const name of ["Move to remote", "Merge back"]) await expect(menu.getByRole("menuitem", { name })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Settings" }).click();
    for (const name of ["Collaboration", "Checkpointing"]) await expect(page.getByRole("button", { name: new RegExp(`^${name}`) })).toBeVisible();
    // The e2e server runs with every development flag on, so Lite shows the flagged MetaHarnesses item too.
    await expect(page.getByRole("button", { name: /^MetaHarnesses/ })).toBeVisible();
    await expect(page.getByText("Voice announcements")).toHaveCount(0);
    await page.keyboard.press("Escape");

    await views.getByRole("button", { name: "Artifacts" }).click();
    await expect(page.getByRole("region", { name: "Session artifacts" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Code explorer" })).toHaveCount(0);
    await page.locator(".rd-group-name", { hasText: folder }).click();
    const folderView = page.getByRole("region", { name: `Workspace ${folder}` });
    await expect(folderView.getByRole("tab")).toHaveText(["Overview", "Artifacts"]);
    await expect(folderView.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
    await expect(folderView.getByRole("complementary", { name: "Workspace overview" })).toBeVisible();
    await page.getByRole("button", { name: "Overview", exact: true }).click();
    await expect(page.getByRole("heading", { name: /Control tower/ })).toBeVisible();
    await expect(page.getByLabel("Message Oracle")).toHaveCount(0);
    await expect(page.getByRole("article", { name: "Remote sessions", exact: true })).toHaveCount(0);
    await page.waitForTimeout(3500); // past the inbox and relay poll intervals
  });
  expect(requests).toContain("/edition");
  expect(requests).toContain("/control-tower");
  expect(requests.some(path => path.endsWith("/artifacts"))).toBe(true);
  expect(requests.filter(path => LITE_UNAVAILABLE.some(pattern => pattern.test(path)))).toEqual([]);
});

test("desktop folders without the inbox capability use core HTTP despite a native collaboration bridge", async ({ page }) => {
  await forEdition(page, "lite", LITE);
  // Explicitly disabled collaboration still uses the core folder routes.
  await page.route("**/edition", route => route.fulfill({ json: { id: "lite", features: LITE.filter(feature => feature !== "inbox") } }));
  const nativeCalls: string[] = [];
  await page.exposeFunction("recordNativeCollaboration", (operation: string) => { nativeCalls.push(operation); });
  await page.addInitScript(() => {
    window.__rubbertermDesktop = { currentTarget: "local", canCollaborate: true,
      targets: [{ id: "local", name: "This Mac" }] };
    window.webkit = { messageHandlers: { launchRequest: { postMessage: async (raw: unknown) => {
      const { operation } = raw as { operation: string };
      if (operation.startsWith("collaboration-")) {
        await (window as Window & { recordNativeCollaboration: (operation: string) => Promise<void> }).recordNativeCollaboration(operation);
        throw new Error("This action is unavailable in Duckterm Lite");
      }
      return {};
    } } } };
  });

  const suffix = Date.now();
  const parent = `Lite folders ${suffix}`;
  const original = `${parent}/Draft`;
  const renamedLeaf = `Renamed ${suffix}`;
  const renamed = `${parent}/${renamedLeaf}`;
  const key = `lite-folder-agent-${suffix}`;
  const name = "Lite folder agent";
  const header = (folder: string) => page.locator(".rd-group-head").filter({
    has: page.getByRole("button", { name: `Terminal colors for ${folder}`, exact: true }),
  });
  async function coreWrite(method: string, path: string, body: object | null, action: () => Promise<void>) {
    const [response] = await Promise.all([
      page.waitForResponse(response => response.url() === `${base()}${path}` && response.request().method() === method),
      action(),
    ]);
    expect(response.status()).toBe(200);
    if (body) expect(response.request().postDataJSON()).toEqual(body);
  }
  async function persistedGroup() {
    const response = await page.request.get(`${base()}/sessions/${key}`);
    expect(response.ok()).toBeTruthy();
    const session = await response.json();
    expect(session.test).toBe(1);
    return session.grp || "";
  }

  try {
    await seedSession(key, { name, runtime: "generic", test: true });
    await page.goto(base());
    await page.getByRole("button", { name: "New", exact: true }).click();
    await page.getByRole("button", { name: "New workspace", exact: true }).click();
    await page.getByPlaceholder("e.g. payments").fill(original);
    await coreWrite("POST", "/folders", { name: original }, async () => {
      await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    });
    await expandFolder(page, parent);
    await expect(header(original)).toBeVisible();

    const row = page.locator(".rd-row", { has: page.getByText(name, { exact: true }) });
    await row.click({ button: "right" });
    await page.getByRole("menuitem", { name: "Move to workspace", exact: true }).click();
    const picker = page.getByRole("dialog", { name: `Move ${name} to workspace` });
    await picker.getByRole("button", { name: original, exact: true }).click();
    await coreWrite("PATCH", `/sessions/${key}`, { group: original }, async () => {
      await picker.getByRole("button", { name: "Move", exact: true }).click();
    });
    await expect(picker).toHaveCount(0);
    expect(await persistedGroup()).toBe(original);
    await expandFolder(page, original);
    await expect(header(original).locator("..").locator(".rd-row", { hasText: name })).toBeVisible();

    await coreWrite("PATCH", `/folders/${encodeURIComponent(original)}`, { name: renamedLeaf }, async () => {
      const prompt = page.waitForEvent("dialog").then(dialog => dialog.accept(renamedLeaf));
      await header(original).locator(".rd-group-name").dblclick();
      await prompt;
    });
    await expect(header(renamed)).toBeVisible();
    await expect(header(original)).toHaveCount(0);
    expect(await persistedGroup()).toBe(renamed);

    await header(renamed).hover();
    await coreWrite("PATCH", `/folders/${encodeURIComponent(renamed)}`, { parent: "" }, async () => {
      await header(renamed).getByTitle("Move this workspace to the top level", { exact: true }).click();
    });
    await expect(header(renamedLeaf)).toBeVisible();
    await expect(header(renamed)).toHaveCount(0);
    expect(await persistedGroup()).toBe(renamedLeaf);
    await page.reload();
    await expandFolder(page, renamedLeaf);
    await expect(header(renamedLeaf).locator("..").locator(".rd-row", { hasText: name })).toBeVisible();

    await header(renamedLeaf).hover();
    await coreWrite("DELETE", `/folders/${encodeURIComponent(renamedLeaf)}`, null, async () => {
      const confirm = page.waitForEvent("dialog").then(dialog => dialog.accept());
      await header(renamedLeaf).getByTitle("Delete workspace and its nested workspaces (sessions return to Ungrouped)", { exact: true }).click();
      await confirm;
    });
    await expect(header(renamedLeaf)).toHaveCount(0);
    expect(await persistedGroup()).toBe("");
    await page.reload();
    await expect(row).toBeVisible();
    await expect(page.locator(".rd-group-body .rd-row", { hasText: name })).toHaveCount(0);
    const folders = await page.request.get(`${base()}/folders`);
    expect(folders.ok()).toBeTruthy();
    const saved = (await folders.json()).folders as string[];
    for (const deleted of [original, renamed, renamedLeaf]) expect(saved).not.toContain(deleted);
    expect(nativeCalls).toEqual([]);
  } finally {
    await apiDelete(`/sessions/${key}`);
    await apiDelete(`/folders/${encodeURIComponent(parent)}`);
    await apiDelete(`/folders/${encodeURIComponent(renamedLeaf)}`);
  }
});

test("Code separates explorer and artifacts and offers folder chat without the Oracle", async ({ page }) => {
  await forEdition(page, "code", CODE);
  const requests = recordRequests(page);
  await withSession("code-agent", async folder => {
    await open(page, folder, "code-agent");
    const views = page.locator(".rd-view-toggle");
    for (const name of ["Timeline", "Code explorer", "Artifacts", "PRs"]) await expect(views.getByRole("button", { name, exact: true })).toBeVisible();
    await expect(views.getByRole("button", { name: /^Inbox/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Oracle", exact: true })).toHaveCount(0);
    await views.getByRole("button", { name: "Code explorer" }).click();
    const files = page.getByRole("region", { name: "Code explorer" });
    await files.getByRole("button", { name: /notes.txt/ }).click();
    await expect(files).toContainText("EDITION_FILE");
    await expect(files.getByRole("textbox", { name: "Filter loaded files" })).toBeVisible();
    await page.locator(".rd-group-name", { hasText: folder }).click();
    const folderView = page.getByRole("region", { name: `Workspace ${folder}` });
    await expect(folderView.getByRole("tab")).toHaveText(["Overview", "Chat", "Artifacts", "Pull requests"]);
    await expect(folderView.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true");
    const draft = folderView.getByRole("textbox", { name: "Ask this workspace" });
    await draft.fill("Keep this unsent draft");
    await folderView.getByRole("tab", { name: "Overview" }).click();
    await folderView.getByRole("tab", { name: "Chat" }).click();
    await expect(draft).toHaveValue("Keep this unsent draft");
    await page.getByRole("button", { name: "Overview", exact: true }).click();
    await expect(page.getByRole("heading", { name: /Control tower/ })).toBeVisible();
    await expect(page.getByLabel("Message Oracle")).toHaveCount(0);
    await expect(page.getByRole("article", { name: "Remote sessions", exact: true })).toHaveCount(0);
    await page.waitForTimeout(3500);
  });
  expect(requests).toContain("/control-tower");
  expect(requests.filter(path => /^\/relay|^\/oracle|^\/fleet\/ask/.test(path))).toEqual([]);
});

test("Full keeps every view, including pull request review", async ({ page }) => {
  await forEdition(page, "full", FULL);
  await withSession("full-agent", async folder => {
    await open(page, folder, "full-agent");
    const views = page.locator(".rd-view-toggle");
    for (const name of ["Timeline", "Code explorer", "Artifacts", "PRs"]) await expect(views.getByRole("button", { name, exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Oracle", exact: true })).toBeVisible();
    await page.locator(".rd-group-name", { hasText: folder }).click();
    // e2e turns every development flag on (global-setup), so autopilot's Flows tab shows too.
    await expect(page.getByRole("region", { name: `Workspace ${folder}` }).getByRole("tab")).toHaveText(["Overview", "Chat", "Artifacts", "Pull requests", "Flows"]);
  });
});

test("an unavailable edition keeps only the core instead of assuming Full", async ({ page }) => {
  await page.route("**/edition", route => route.fulfill({ status: 503, json: { error: "Unavailable" } }));
  const requests = recordRequests(page);
  await withSession("unknown-agent", async folder => {
    await open(page, folder, "unknown-agent");
    await expect(page.getByText(/Feature list unavailable/)).toBeVisible();
    const tabs = page.locator(".rd-view-toggle button:not(.rd-session-back)");
    await expect(tabs).toHaveCount(3);
    await expect(tabs.nth(0)).toHaveAccessibleName("Terminal");
    await expect(tabs.nth(1)).toHaveAccessibleName("Messages");
    await expect(tabs.nth(2)).toHaveAccessibleName(/Shell/);
  });
  expect(requests.filter(path => ADVANCED.some(pattern => pattern.test(path)))).toEqual([]);
});
