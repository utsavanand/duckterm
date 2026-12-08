import { expect, test } from "@playwright/test";
import { api, apiPost, apiDelete, base } from "./helpers";

test("shell screen fits its panel and keeps the latest output visible", async ({ page }) => {
  if (process.env.RD_TEST_DEVELOPMENT_FLAGS === "") {
    const edition = await (await api("/edition")).json();
    expect(edition.features).not.toContain("multiple_shells");
    expect(edition.features).not.toContain("floating_agents");
  }
  const launched = await apiPost("/sessions/launch", { command: "cat", cwd: "/tmp", name: "Shell fit review", in_terminal: false, test: true });
  expect(launched.status).toBe(200);
  const key = String(launched.body.session_key);
  try {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto(base());
    await page.locator(".rd-row-name", { hasText: "Shell fit review" }).click();
    await page.locator("#rd-shell-toggle button").click();
    const shell = page.getByRole("region", { name: "Session shell" });
    const content = shell.locator(".rd-shell-content"), screen = shell.locator(".xterm-screen");
    for (const theme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: theme });
      await page.setViewportSize({ width: theme === "light" ? 1280 : 1440, height: 800 });
      await expect.poll(async () => {
        const outer = await content.boundingBox(), inner = await screen.boundingBox();
        return !!outer && !!inner && inner.height > 20 && inner.width > 100 &&
          inner.y >= outer.y && inner.y + inner.height <= outer.y + outer.height + 1 &&
          inner.x + inner.width <= outer.x + outer.width + 1;
      }).toBe(true);
      await expect(shell.locator(".xterm-rows")).toContainText(/\S/);
      await shell.locator(".xterm-helper-textarea").focus();
      const markerText = `FIT_${theme}`;
      await page.keyboard.type(`seq 1 40; printf '\\nFIT_%s\\n' ${theme}\n`);
      await expect(shell.locator(".xterm-rows")).toContainText(markerText);
      const line = shell.locator(".xterm-rows > div").filter({ hasText: markerText }).last();
      const marker = await line.boundingBox(), outer = await content.boundingBox();
      expect(marker!.y + marker!.height).toBeLessThanOrEqual(outer!.y + outer!.height + 1);
      if (process.env.SHELL_SCREENSHOTS) await page.screenshot({ path: `/tmp/shell-fit-${process.env.RD_TEST_EDITION}-${theme}.png` });
    }
  } finally { await apiPost(`/sessions/${key}/stop`); await apiDelete(`/sessions/${key}`); }
});
