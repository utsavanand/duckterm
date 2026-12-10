import { sessionMenu } from "./helpers";
import { expect, test } from "@playwright/test";
import { apiDelete, apiPatch, apiPost, expandFolder, postEvent, seedSession } from "./helpers";

// A session with a `group` renders under a collapsible folder header in the left
// panel, and clicking the header collapses/expands it. (Drag-and-drop assignment
// is exercised manually; here we drive the render path via the API.)
test("a grouped session shows under its folder header and collapses", async ({
  page,
}) => {
  const key = `e2e-group-${Date.now()}`;
  // Move it into a folder the way a drag-drop would (PATCH group on /sessions/:key).
  await seedSession(key, { name: key, group: "Billing" });

  await page.goto("/");

  // Folders start collapsed; expanding reveals the nested session.
  const header = page.locator(".rd-group-head", { hasText: "Billing" });
  await expect(header).toBeVisible();
  await expect(header.locator(".rd-group-caret")).toHaveText("▸");
  await expandFolder(page, "Billing");
  const groupBody = page.locator(".rd-group", { hasText: "Billing" });
  await expect(groupBody.locator(".rd-row", { hasText: key })).toBeVisible();

  // Collapsing the header hides the rows (click the name area — the header's
  // geometric center may land on one of its action buttons).
  await header.locator(".rd-group-caret").click();
  await expect(
    page.locator(".rd-group-body .rd-row", { hasText: key }),
  ).toHaveCount(0);
});

// The "New folder" button creates an empty folder that persists and shows in the
// left panel before any session is moved into it.
test("New folder button creates an empty folder", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.getByRole("button", { name: "New workspace" }).click();
  const name = `Folder-${Date.now()}`;
  await page.getByPlaceholder("e.g. payments").fill(name);
  await page.getByRole("button", { name: "Create workspace" }).click();

  // It appears as a (empty) folder header in the left panel.
  await expect(page.locator(".rd-group-head", { hasText: name })).toBeVisible();
});

// Sessions inside a NESTED folder must render indented under it — this
// regressed when folder depth and fork depth shared one prop, leaving grouped
// rows flush-left as if they were outside their folder.
test("a session in a nested folder renders indented under it", async ({
  page,
}) => {
  const key = `e2e-nest-${Date.now()}`;
  await seedSession(key, { name: key, group: "Parent/Child" });

  await page.goto("/");
  await expandFolder(page, "Parent/Child");
  const row = page.locator(".rd-row", { hasText: key });
  await expect(row).toBeVisible();
  const childHead = page.locator(".rd-group-head", { hasText: "Child" });
  await expect(childHead).toBeVisible();
  const headPad = await childHead.evaluate(
    (el) => parseInt(getComputedStyle(el).paddingLeft),
  );
  expect(headPad).toBeGreaterThan(14); // Child itself is nested under Parent
  // Poll: the row renders Ungrouped until the client refetches its group,
  // then jumps into the folder — wait for the settled indent.
  await expect
    .poll(() =>
      row.evaluate((el) => parseInt(getComputedStyle(el).paddingLeft)),
    )
    .toBeGreaterThan(headPad);
});

// Double-clicking a folder name renames it; grouped sessions follow.
test("double-click renames a folder and its session follows", async ({
  page,
}) => {
  const key = `e2e-ren-${Date.now()}`;
  const from = `Old-${Date.now()}`;
  await seedSession(key, { name: key, group: from });

  await page.goto("/");
  await expandFolder(page, from);
  // Wait until the session has settled INSIDE the folder before renaming —
  // the rename handler re-groups known sessions, so it must know this one.
  await expect(
    page.locator(".rd-group", { hasText: from }).locator(".rd-row", { hasText: key }),
  ).toBeVisible();
  const to = `Ren-${Date.now()}`;
  const dialog = page
    .waitForEvent("dialog", { timeout: 5000 })
    .then((d) => d.accept(to));
  await page
    .locator(".rd-group-head", { hasText: from })
    .locator(".rd-group-name")
    .dblclick();
  await dialog;

  const renamed = page.locator(".rd-group-head", { hasText: to });
  await expect(renamed).toBeVisible();
  await expect(page.locator(".rd-group-head", { hasText: from })).toHaveCount(0);
  await expandFolder(page, to);
  const body = page.locator(".rd-group", { hasText: to });
  await expect(body.locator(".rd-row", { hasText: key })).toBeVisible();
});

// Ungroup via the row's explicit button (drag-to-UNGROUPED also works, but a
// visible control is the discoverable path).
test("Ungroup button moves a session out of its folder", async ({ page }) => {
  const key = `e2e-ung-${Date.now()}`;
  const folder = `Grp-${Date.now()}`;
  await seedSession(key, { name: key, group: folder });

  await page.goto("/");
  await expandFolder(page, folder);
  const row = page.locator(".rd-row", { hasText: key });
  await expect(row).toBeVisible();
  await row.locator(".rd-row-click").click();
  await (await sessionMenu(page)).getByRole("menuitem", { name: "Remove from workspace" }).click();

  // The row now renders in the root drop zone, not inside any folder body.
  await expect(
    page.locator(".rd-group-body .rd-row", { hasText: key }),
  ).toHaveCount(0);
  await expect(page.locator(".rd-row", { hasText: key })).toBeVisible();
});

// Un-nest a folder to the top level via its header button.
test("nested folder moves to top level via the unnest button", async ({
  page,
}) => {
  const key = `e2e-unn-${Date.now()}`;
  const parent = `Top-${Date.now()}`;
  const child = `Inner-${Date.now()}`;
  await seedSession(key, { name: key, group: `${parent}/${child}` });
  try {
    await page.goto("/");
    await expandFolder(page, parent);
    const inner = page.locator(".rd-group-head").filter({
      has: page.getByRole("button", { name: `Terminal colors for ${parent}/${child}`, exact: true }),
    });
    await expect(inner).toBeVisible();
    await inner.hover();
    await inner.locator(".rd-group-unnest").click();

    // The moved folder is top-level, and its session follows the move.
    const moved = page.getByRole("button", { name: `Terminal colors for ${child}`, exact: true }).locator("xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' rd-group-head ')][1]");
    await expect(moved).toBeVisible();
    await expect.poll(() => moved.evaluate((el) => parseInt(getComputedStyle(el).paddingLeft))).toBe(14);
    await expect(inner).toHaveCount(0);
    await expandFolder(page, child);
    const body = page.locator(".rd-group", { has: moved });
    await expect(body.locator(".rd-row", { hasText: key })).toBeVisible();
  } finally {
    await apiDelete(`/sessions/${key}`);
    await apiDelete(`/folders/${encodeURIComponent(parent)}`);
    await apiDelete(`/folders/${encodeURIComponent(child)}`);
  }
});

// A terminated session keeps Notes and destructive cleanup. Running-session
// actions disappear, and a watched one no longer offers Stop watching.
test("terminated session rows show only end-state actions", async ({
  page,
}) => {
  const key = `e2e-ended-${Date.now()}`;
  await seedSession(key, { name: key });
  await postEvent({ event_type: "SessionEnd", session_key: key });

  await page.goto("/");
  const row = page.locator(".rd-row", { hasText: key });
  await expect(row).toBeVisible();
  await row.locator(".rd-row-click").click();
  await expect((await sessionMenu(page)).getByRole("menuitem", { name: "Delete permanently" })).toBeVisible();
  await expect((await sessionMenu(page)).getByRole("menuitem", { name: "Notes", exact: true })).toBeVisible();
  for (const gone of ["Rename", "Checkpoint", "Fork", "Stop watching"]) {
    await expect((await sessionMenu(page)).getByRole("menuitem", { name: gone })).toHaveCount(0);
  }
});

// A reload models the new dashboard mount after a native app restart.
test("restart collapses parent and nested folders without losing sessions", async ({ page }) => {
  const key = `e2e-restart-folder-${Date.now()}`;
  const parent = `Restart-${Date.now()}`;
  await seedSession(key, { name: key, group: `${parent}/Child` });
  try {
    await page.goto("/");
    const parentHead = page.locator(".rd-group-head", { hasText: parent });
    const row = page.locator(".rd-row", { hasText: key });
    await expect(parentHead.locator(".rd-group-caret")).toHaveText("▸");
    await expect(row).toHaveCount(0);
    await expandFolder(page, `${parent}/Child`);
    await expect(row).toBeVisible();
    await row.click();
    await expect(row).toHaveClass(/selected/);
    await page.reload();
    // Wait for the saved selection to resolve, even though its row stays hidden.
    await expect(page.locator(".rd-context-pane > .rd-panel-head > span")).toHaveText(key);
    await expect(parentHead.locator(".rd-group-caret")).toHaveText("▸");
    await expect(row).toHaveCount(0);
    await expandFolder(page, parent);
    const childHead = page.locator(".rd-group-head", { hasText: "Child" }).filter({ has: page.getByRole("button", { name: `View interactions in ${parent}/Child`, exact: true }) });
    await expect(childHead.locator(".rd-group-caret")).toHaveText("▸");
    await expect(row).toHaveCount(0);
    await expandFolder(page, `${parent}/Child`);
    await expect(row).toBeVisible();
    await expect(row).toHaveClass(/selected/);
  } finally {
    await apiDelete(`/sessions/${key}`);
    await apiDelete(`/folders/${encodeURIComponent(parent)}`);
  }
});

// Empty folders have no session events/count change to refresh the sidebar.
test("empty folders created and moved elsewhere appear without reloading", async ({ page }) => {
  const root = `Empty-sync-${Date.now()}`;
  const child = `${root}/Child`;
  const source = `Empty-source-${Date.now()}`;
  await apiPost("/folders", { name: root });
  await apiPost("/folders", { name: source });
  try {
    await page.goto("/");
    const rootPhone = page.getByRole("button", { name: `View interactions in ${root}`, exact: true });
    await expect(rootPhone).toBeVisible();
    await expandFolder(page, root);
    await apiPost("/folders", { name: child });
    const childPhone = page.getByRole("button", { name: `View interactions in ${child}`, exact: true });
    await expect(childPhone).toBeVisible({ timeout: 8000 });
    await expect(childPhone.locator("xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' rd-group-head ')][1]").locator(".rd-group-count")).toHaveText("0");
    expect((await apiPatch(`/folders/${encodeURIComponent(source)}`, { parent: root })).status).toBe(200);
    const moved = page.getByRole("button", { name: `View interactions in ${root}/${source}`, exact: true });
    await expect(moved).toBeVisible({ timeout: 8000 });
    await expect(page.getByRole("button", { name: `View interactions in ${source}`, exact: true })).toHaveCount(0);
    await expect(moved.locator("xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' rd-group-head ')][1]").locator(".rd-group-count")).toHaveText("0");
    await page.reload();
    await expandFolder(page, root);
    await expect(childPhone).toBeVisible();
    await expect(moved).toBeVisible();
  } finally {
    await apiDelete(`/folders/${encodeURIComponent(root)}`);
    await apiDelete(`/folders/${encodeURIComponent(source)}`);
  }
});

test("folder remains visible after its last session is ungrouped", async ({ page }) => {
  const folder = `Empty-after-move-${Date.now()}`;
  const key = await seedSession(`empty-last-${Date.now()}`, { name: "Last session", group: folder });
  try {
    await page.goto("/");
    await expandFolder(page, folder);
    const row = page.locator(".rd-row", { has: page.getByText("Last session", { exact: true }) });
    await row.locator(".rd-row-click").click();
    await (await sessionMenu(page)).getByRole("menuitem", { name: "Remove from workspace", exact: true }).click();
    const header = page.getByRole("button", { name: `View interactions in ${folder}`, exact: true }).locator("xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' rd-group-head ')][1]");
    await expect(header).toBeVisible();
    await expect(header.locator(".rd-group-count")).toHaveText("0");
    await page.reload();
    await expect(header).toBeVisible();
    await expect(header.locator(".rd-group-count")).toHaveText("0");
  } finally {
    await apiDelete(`/sessions/${key}`);
    await apiDelete(`/folders/${encodeURIComponent(folder)}`);
  }
});
