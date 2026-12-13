import { expect, test } from "@playwright/test";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { readOwnedState } from "./run-state";
import { workspaceHeader, apiDelete, apiPost, base, expandFolder, postEvent, seedSession } from "./helpers";

test("filters across folders, persists choices, and restores expansion and selected session", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: "dark" });
  const keys = ["filter-active", "filter-waiting", "filter-idle"];
  const folders = ["Filter project", "Filter project/Design"];
  try {
    for (const name of folders) await apiPost("/folders", { name });
    await seedSession(keys[0], { name: "filter-active", group: folders[0], runtime: "codex" });
    await seedSession(keys[1], { name: "filter-waiting", group: folders[1], runtime: "claude-code" });
    await postEvent({ session_key: keys[1], event_type: "PermissionRequest", runtime: "claude-code" });
    await seedSession(keys[2], { name: "filter-idle", group: folders[1], runtime: "codex" });
    await postEvent({ session_key: keys[2], event_type: "Notification", notification_type: "idle_prompt", runtime: "codex" });
    await page.goto(base());
    await expandFolder(page, folders[0]);
    await page.locator(".rd-row-name", { hasText: "filter-active" }).click();
    const filters = page.getByRole("region", { name: "Session filters" });
    const toggle = page.getByRole("button", { name: /^Filters(?:,|$)/ });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(filters).toBeHidden();
    await toggle.click();
    await expect(filters.getByRole("button", { name: /^Remote 0$/ })).toBeVisible();
    const statusRows = await filters.locator('.rd-filter-chips').first().evaluate(el => [...el.children].slice(0, 4).map(child => child.getBoundingClientRect().top));
    // Compact Home-style sidebar wraps status chips without truncating labels.
    expect(new Set(statusRows).size).toBe(2);
    const chipFit = await filters.locator('.rd-filter-chip').evaluateAll(chips => chips.every(chip => chip.scrollWidth <= chip.clientWidth));
    expect(chipFit).toBe(true);
    const spacing = await filters.locator('.rd-filter-group').evaluateAll(groups => groups.map(group => getComputedStyle(group).gap));
    expect(spacing).toEqual(["7px", "7px", "7px"]);
    const waiting = filters.getByRole("button", { name: /^Waiting / });
    await waiting.focus();
    await page.keyboard.press("Space");
    await expect(waiting).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".rd-row-name", { hasText: "filter-active" })).toHaveCount(0);
    await expect(page.locator(".rd-row-folder", { hasText: folders[1] })).toBeVisible();
    await expect(page.locator(".rd-row-name", { hasText: "filter-waiting" })).toBeVisible();
    // Filtered rows keep their Focus pin without selecting a different terminal.
    await page.locator(".rd-agents").getByRole("button", { name: "Pin filter-waiting", exact: true }).click();
    await expect(page.locator(".rd-agents").getByRole("button", { name: "Unpin filter-waiting", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".rd-context-pane > .rd-panel-head")).toContainText("filter-active");
    // A different harness must produce an explicit empty state, not a blank tree.
    await filters.getByRole("button", { name: /^Codex / }).click();
    await expect(page.getByText("No sessions match these filters.")).toBeVisible();
    await filters.getByRole("button", { name: /^Codex / }).click();
    await waiting.focus();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: `Collapse ${folders[0]}`, exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: `Expand ${folders[1]}`, exact: true })).toBeVisible();
    await expect(page.locator(".rd-row.selected")).toContainText("filter-active");
    const phone = workspaceHeader(page, `${folders[0]}`).locator(".rd-group-name");
    await phone.focus();
    await expect(workspaceHeader(page, folders[0]).locator(".rd-workspace-actions")).toBeVisible();
    await waiting.click();
    await toggle.click();
    await expect(toggle).toHaveAccessibleName("Filters, 1 active");
    await expect(waiting).toBeHidden();
    await expect(filters.getByRole("button", { name: "Clear filters" })).toBeVisible();
    await page.reload();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(waiting).toBeHidden();
    await expect(page.locator(".rd-row-name", { hasText: "filter-waiting" })).toBeVisible();
    await toggle.click();
    await page.reload();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(waiting).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".rd-row-name", { hasText: "filter-waiting" })).toBeVisible();
    await expect(page.locator(".rd-pin-strip")).toHaveCount(0);
    await expect(page.locator(".rd-brand-name")).toHaveText(/^Duck(Teams|Works)$/);
    await expect(page.locator(".rd-brand-term")).toHaveCSS("color", await page.locator(".rd-brand-name").evaluate(el => getComputedStyle(el).color));
    await page.screenshot({ path: "/tmp/sidebar-filters-implemented-dark.png" });
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page.getByRole("combobox", { name: "Sidebar density" }).selectOption("compact");
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await expect(waiting.locator(".rd-filter-chip-label")).toBeVisible();
    await page.emulateMedia({ colorScheme: "light" });
    await page.screenshot({ path: "/tmp/sidebar-filters-implemented-light-compact.png" });
    const bounds = await page.locator(".rd-sidebar-filters").evaluate(el => ({ width: el.clientWidth, scroll: el.scrollWidth }));
    expect(bounds.scroll).toBeLessThanOrEqual(bounds.width);
    await page.setViewportSize({ width: 1000, height: 780 });
    const row = page.locator(".rd-row-name", { hasText: "filter-waiting" });
    await row.scrollIntoViewIfNeeded();
    await expect(row).toBeInViewport();
    await row.click();
    await expect(page.locator(".rd-row.selected")).toContainText("filter-waiting");
  } finally {
    for (const key of keys) await apiDelete(`/sessions/${key}`);
    for (const name of folders.reverse()) await apiDelete(`/folders/${encodeURIComponent(name)}`);
  }
});

test("background work stays Working and an owner question takes Waiting priority", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const key = `e2e-background-filter-${Date.now()}`;
  const nativeId = `${key}-native`;
  const directory = join(readOwnedState().home, "test-claude", "projects", "checkpoint-fixtures");
  const transcript = join(directory, `${nativeId}.jsonl`);
  const question = "Can I push it and open the PR for release-dev? It's a server-only change.";
  try {
    await seedSession(key, { name: key, runtime: "claude-code", session_id: nativeId });
    const background_tasks = [{ id: "test-shell", type: "shell", status: "running" }];
    await postEvent({ session_key: key, event_type: "Stop", background_tasks });
    await page.goto(base());
    await page.getByRole("button", { name: /^Filters(?:,|$)/ }).click();
    const filters = page.getByRole("region", { name: "Session filters" });
    const working = filters.getByRole("button", { name: /^Working / });
    const waiting = filters.getByRole("button", { name: /^Waiting / });
    await working.click();
    const row = page.locator(".rd-row-name", { hasText: key });
    await expect(row).toBeVisible();
    await postEvent({ session_key: key, event_type: "Notification", notification_type: "idle_prompt" });
    await expect(row).toBeVisible();
    // A hook hint alone is not evidence. Match it to a saved assistant reply
    // in the disposable test home before expecting Waiting or an answer rule.
    mkdirSync(directory, { recursive: true });
    writeFileSync(transcript, JSON.stringify({ type: "assistant",
      message: { role: "assistant", content: [{ type: "text", text: question }] } }) + "\n");
    await postEvent({ session_key: key, event_type: "Stop", background_tasks,
      last_assistant_message: question });
    await expect(row).toHaveCount(0);
    await working.click();
    await waiting.click();
    await expect(row).toBeVisible();
    await page.reload();
    await expect(row).toBeVisible();
    await page.screenshot({ path: "/tmp/duckterm-background-waiting.png" });
    await postEvent({ session_key: key, event_type: "UserPromptSubmit", prompt: "Yes" });
    await expect(row).toHaveCount(0);
    await waiting.click();
    await working.click();
    await expect(row).toBeVisible();
    await postEvent({ session_key: key, event_type: "Stop", background_tasks: [] });
    // The existing 30-second post-turn grace ends at the native idle notice.
    await postEvent({ session_key: key, event_type: "Notification", notification_type: "idle_prompt" });
    await page.reload();
    await expect(row).toHaveCount(0);
  } finally {
    await apiDelete(`/sessions/${key}`);
    rmSync(transcript, { force: true });
  }
});
