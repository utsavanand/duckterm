import { expect, test } from "@playwright/test";
import { apiDelete, apiPost, sessionMenu } from "./helpers";

test("action menus align Float with other labels and remain usable in both themes and short windows", async ({ page }) => {
  const result = await apiPost("/sessions/launch", { command: "cat", cwd: "/tmp", name: "Menu styling review", test: true, in_terminal: false });
  expect(result.status).toBe(200);
  const key = String(result.body.session_key);
  await page.addInitScript(() => {
    window.__rubbertermDesktop = { currentTarget: "local", targets: [{ id: "local", name: "This Mac" }], canFloatAgents: true, floatingKeys: [] };
    window.webkit = { messageHandlers: { agentWindow: { postMessage: async () => ({ keys: [], restore: [] }) } } };
  });
  try {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/");
    await page.locator(".rd-row-name", { hasText: "Menu styling review" }).click();
    for (const theme of ["dark", "light"] as const) {
      await page.emulateMedia({ colorScheme: theme });
      const menu = await sessionMenu(page);
      const float = menu.getByRole("menuitem", { name: "Float agent", exact: true });
      await expect(float).toBeVisible();
      await expect(float).not.toHaveAttribute("title", "Float agent");
      const layout = await menu.locator(".rd-action-menu-content").evaluateAll(rows => rows.map(row => {
        const icon = row.querySelector("svg")!.getBoundingClientRect();
        const label = row.querySelector(".rd-action-menu-label")!.getBoundingClientRect();
        return { x: label.x, icon: icon.width, gap: label.x - icon.right };
      }));
      expect(layout.length).toBeGreaterThan(5);
      for (const row of layout) {
        expect(row.x).toBeCloseTo(layout[0].x);
        expect(row.icon).toBe(16);
        expect(row.gap).toBe(10);
      }
      await float.focus();
      await page.keyboard.press("ArrowDown");
      await expect(menu.getByRole("menuitem", { name: "Rename", exact: true })).toBeFocused();
      await page.screenshot({ path: `/tmp/action-menu-${theme}.png` });
      await page.keyboard.press("Escape");
      await expect(menu).toHaveCount(0);
      await page.getByRole("button", { name: "New", exact: true }).click();
      const create = page.getByRole("button", { name: "New session", exact: true });
      await expect(create).toBeFocused();
      expect((await create.locator("svg").boundingBox())!.width).toBe(16);
      await page.keyboard.press("ArrowDown");
      await page.keyboard.press("ArrowUp");
      await expect(create).toBeFocused();
      await expect(create).toHaveCSS("outline-width", "1px");
      await expect(create).toHaveCSS("outline-offset", "-1px");
      const iconColor = await create.locator("svg").evaluate(icon => getComputedStyle(icon).color);
      await expect(create).toHaveCSS("outline-color", iconColor);
      await page.screenshot({ path: `/tmp/new-menu-focus-${theme}.png` });
      await page.keyboard.press("Escape");
    }
    await page.setViewportSize({ width: 900, height: 520 });
    const menu = await sessionMenu(page);
    const box = (await menu.boundingBox())!;
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(520);
    await page.keyboard.press("End");
    await expect(menu.getByRole("menuitem", { name: "Archive", exact: true })).toBeFocused();
    await page.screenshot({ path: "/tmp/action-menu-short.png" });
  } finally {
    await apiPost(`/sessions/${key}/stop`);
    await apiDelete(`/sessions/${key}`);
  }
});
