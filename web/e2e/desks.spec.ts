import { test, expect } from "./test";
import { api, apiDelete, apiPost, base } from "./helpers";
for (const theme of ["dark", "light"]) test(`Desks save independently, lock layout and retain terminal input in ${theme}`, async ({ page }, testInfo) => {
  const keys: string[] = [];
  try {
    for (const name of ["Desk UI", "Desk QA", "Desk API"]) {
      const result = await apiPost("/sessions/launch", { command: "sh -c 'echo DESK_READY; exec cat'", cwd: "/tmp", name, in_terminal: false, test: true });
      expect(result.status).toBe(200); const key = String(result.body.session_key); keys.push(key);
      expect((await api(`/sessions/${key}/focus-pin`, { method: "PUT", body: JSON.stringify({ pinned: true }) })).ok).toBe(true);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript(value => localStorage.setItem("rd-theme", value), theme);
    // Exercise real HTML overlays against the native embed/unembed contract.
    await page.addInitScript(() => {
      window.__rubbertermDesktop = { currentTarget: "local", targets: [], canBrowseInApp: true, canEmbedBrowser: true };
      window.webkit = { messageHandlers: { browserPane: { postMessage: async value => {
        const request = value as { operation: string; key: string };
        if (request.operation === "embed" || request.operation === "unembed") {
          document.documentElement.dataset.browserEmbedded = String(request.operation === "embed");
          if (request.operation === "embed") document.documentElement.dataset.browserSource = request.key;
        }
        return { ok: true };
      } } } };
    });
    await page.goto(base());
    await page.getByTitle("Open saved Desks", { exact: true }).click();
    await expect(page.locator(".rd-grid-tile")).toHaveCount(3);
    const tile = page.locator(".rd-grid-tile").filter({ hasText: "Desk UI" });
    await expect(tile.locator(".xterm-rows")).toContainText("DESK_READY");
    await expect(page.getByLabel("Desk browser", { exact: true })).toHaveCount(0);
    await expect(page.locator("html")).not.toHaveAttribute("data-browser-embedded", "true");
    await page.screenshot({ path: testInfo.outputPath(`desks-browser-minimized-${theme}.png`) });
    await page.getByRole("button", { name: "Restore browser" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-browser-embedded", "true");
    await tile.locator(".xterm-helper-textarea").focus(); await page.keyboard.type("DESK_UNSENT");
    await page.getByRole("button", { name: "Save as desk", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Save as desk" });
    await expect(page.locator("html")).toHaveAttribute("data-browser-embedded", "false");
    await dialog.getByLabel("Name", { exact: true }).fill("Release desk");
    await dialog.getByLabel("Lock layout").check();
    await dialog.getByRole("button", { name: "Save desk", exact: true }).click();
    await expect(page.getByRole("tab", { name: "Release desk", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("button", { name: "Restore browser" })).toBeVisible();
    await expect(page.getByLabel("Desk browser", { exact: true })).toHaveCount(0);
    await expect(page.locator(".rd-grid-cols")).toBeDisabled();
    await expect(tile.getByTitle("Collapse to the dock", { exact: true })).toBeDisabled();
    await expect(tile.locator(".xterm-rows")).toContainText("DESK_UNSENT");
    await page.getByRole("tab", { name: "My desk", exact: true }).click();
    await expect(page.getByRole("button", { name: "Restore browser" })).toBeVisible();
    await tile.getByTitle("Collapse to the dock", { exact: true }).click();
    await expect(page.locator(".rd-grid-tile")).toHaveCount(2);
    await page.getByRole("tab", { name: "Release desk", exact: true }).click();
    await expect(page.locator(".rd-grid-tile")).toHaveCount(3);
    await page.reload();
    await page.getByTitle("Open saved Desks", { exact: true }).click();
    await expect(page.getByRole("tab", { name: "Release desk", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(page.locator(".rd-grid-cols")).toBeDisabled();
    await expect(tile.locator(".xterm-rows")).toContainText("DESK_READY");
    await expect(page.getByLabel("Desk browser", { exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Restore browser" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-browser-embedded", "true");
    const browserSource = await page.locator("html").getAttribute("data-browser-source");
    await page.getByRole("button", { name: "Search Focus sessions" }).click();
    await expect(page.locator(".rd-focus-search-results")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-browser-embedded", "false");
    await page.screenshot({ path: testInfo.outputPath(`desks-search-${theme}.png`) });
    await page.keyboard.press("Escape");
    await expect(page.locator(".rd-focus-search-results")).not.toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-browser-embedded", "true");
    await expect(page.locator("html")).toHaveAttribute("data-browser-source", browserSource!);
    await page.screenshot({ path: testInfo.outputPath(`desks-implemented-${theme}.png`) });
    await page.getByRole("button", { name: "Unlock layout", exact: true }).click();
    await expect(page.locator(".rd-grid-cols")).toBeEnabled();
    // The dialog's Escape must dismiss only the draft, not the Desk.
    await page.getByRole("button", { name: "Save as desk", exact: true }).click();
    await page.keyboard.press("Escape");
    await expect(page.locator(".rd-grid-tile")).toHaveCount(3);
  } finally { for (const key of keys) { await apiPost(`/sessions/${key}/stop`); await apiDelete(`/sessions/${key}`); } }
});
