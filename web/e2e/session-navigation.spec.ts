import { expect, test } from "@playwright/test";
import { api, apiDelete, apiPost, base, postEvent, seedSession } from "./helpers";

test("session Back and Forward preserve drafts; Focus search reveals an unpinned folder match without changing pins or its grid", async ({ page }) => {
  test.setTimeout(90_000);
  const keys: string[] = [];
  const names = ["Navigation main-dev", "Navigation ui-dev", "Navigation main-qa", "Navigation resume"];
  try {
    for (let i = 0; i < 2; i++) {
      const result = await apiPost("/sessions/launch", { command: "sh -c 'echo NAVIGATION_READY; exec cat'", cwd: "/tmp", name: names[i], in_terminal: false, test: true });
      expect(result.status).toBe(200); keys.push(String(result.body.session_key));
    }
    for (let i = 2; i < 4; i++) {
      const key = `navigation-${Date.now()}-${i}`; keys.push(key);
      await seedSession(key, { name: names[i], ...(i === 3 ? { group: "PrepTrack" } : {}) });
    }
    for (const key of keys.slice(0, 3)) expect((await api(`/sessions/${key}/focus-pin`, { method: "PUT", body: JSON.stringify({ pinned: true }) })).ok).toBe(true);
    await postEvent({ event_type: "PermissionRequest", session_key: keys[2] });
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto(base());
    await page.locator(".rd-row-name", { hasText: names[0] }).click();
    let terminal = page.locator(".rd-terminal-slot:visible");
    await expect(terminal.locator(".xterm-rows")).toContainText("NAVIGATION_READY");
    await terminal.locator(".xterm-helper-textarea").focus();
    await page.keyboard.type("DRAFT_STAYS_HERE");
    await expect(terminal.locator(".xterm-rows")).toContainText("DRAFT_STAYS_HERE");
    const rail = page.getByRole("navigation", { name: "Pinned session shortcuts" });
    await rail.getByRole("button", { name: `Open pinned ${names[1]}`, exact: true }).click();
    await page.getByRole("button", { name: `Back to ${names[0]}`, exact: true }).click();
    terminal = page.locator(".rd-terminal-slot:visible");
    await expect(terminal.locator(".xterm-rows")).toContainText("DRAFT_STAYS_HERE");
    await page.getByRole("button", { name: `Forward to ${names[1]}`, exact: true }).click();
    await expect(page.getByRole("button", { name: "No next session", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: `Back to ${names[0]}`, exact: true }).click();
    await expect(page.locator(".rd-terminal-slot:visible .xterm-rows")).toContainText("DRAFT_STAYS_HERE");
    await expect(rail.getByRole("img", { name: "Waiting for your response" })).toBeVisible();
    const waiting = rail.locator(".st-waiting .rd-activity-outline");
    await expect(waiting).toHaveCSS("animation-name", "rd-activity-attention");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(waiting).toHaveCSS("animation-name", "none");
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.screenshot({ path: "/tmp/session-navigation-pins.png" });
    await page.getByRole("button", { name: "Focus · 3", exact: true }).click();
    await expect(page.getByRole("searchbox", { name: "Search sessions and folders" })).toHaveCount(0);
    await expect(page.locator(".rd-grid-tile:visible")).toHaveCount(3);
    const firstGridTerminal = page.locator(".rd-grid-tile").filter({ hasText: names[0] }).locator(".xterm-helper-textarea");
    const gridRows = page.locator(".rd-grid-tile").filter({ hasText: names[0] }).locator(".xterm-rows");
    await expect(gridRows).toContainText("DRAFT_STAYS_HERE");
    await firstGridTerminal.focus(); await page.keyboard.type("GRID_DRAFT");
    await expect(gridRows).toContainText("GRID_DRAFT");
    await page.getByRole("button", { name: "Search Focus sessions" }).click();
    await page.getByRole("searchbox", { name: "Search sessions and folders" }).fill("PrepTrack");
    await expect(page.locator(".rd-focus-search-result")).toHaveCount(1);
    await page.screenshot({ path: "/tmp/session-navigation-search.png" });
    await page.keyboard.press("Escape");
    await expect(page.locator(".rd-grid-title")).toHaveText("Focus · 3 pinned");
    await expect(page.locator(".rd-focus-search-results")).toHaveCount(0);
    await page.getByRole("button", { name: "Search Focus sessions" }).click();
    await page.getByRole("searchbox", { name: "Search sessions and folders" }).fill("PrepTrack");
    await page.keyboard.press("Enter");
    await expect(page.locator(".rd-grid-tile:visible .rd-grid-tile-name")).toHaveText([names[3]]);
    expect((await (await api(`/sessions`)).json()).sessions.find((s: { session_key: string }) => s.session_key === keys[3]).pinned).toBeFalsy();
    await expect(page.getByRole("button", { name: "No next session", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: `Back to ${names[0]}`, exact: true }).click();
    await expect(page.locator(".rd-grid-tile:visible .xterm-rows")).toContainText("GRID_DRAFT");
    await page.getByRole("button", { name: `Forward to ${names[3]}`, exact: true }).click();
    await expect(page.locator(".rd-grid-tile:visible .rd-grid-tile-name")).toHaveText([names[3]]);
    await page.getByRole("button", { name: "▦ Grid", exact: true }).click();
    await expect(page.locator(".rd-grid-tile:visible")).toHaveCount(3);
    await expect(page.locator(".rd-grid-tile").filter({ hasText: names[0] }).locator(".xterm-rows")).toContainText("GRID_DRAFT");
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.getByRole("button", { name: "Search Focus sessions" }).click();
    await expect(page.getByRole("searchbox", { name: "Search sessions and folders" })).toBeInViewport();
    await page.screenshot({ path: "/tmp/session-navigation-laptop.png" });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  } finally {
    for (const key of keys) await apiDelete(`/sessions/${key}`);
  }
});
