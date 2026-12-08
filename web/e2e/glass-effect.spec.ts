import { expect, test } from "@playwright/test";
import { apiPost, apiDelete, base } from "./helpers";

test("optional glass persists, follows both themes and restores the original appearance", async ({ page }) => {
  const launched = await apiPost("/sessions/launch", { command: "sh -c 'printf \"Glass appearance review\\n\"; exec cat'", cwd: "/tmp", name: "Glass review", in_terminal: false, test: true });
  expect(launched.status).toBe(200);
  try {
    await page.setViewportSize({ width: 1440, height: 960 });
    await page.goto(base());
    await page.locator(".rd-row-click", { hasText: "Glass review" }).click();
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    const theme = page.getByRole("combobox", { name: "App theme", exact: true });
    await theme.selectOption("dark");
    const background = await page.locator("body").evaluate(e => getComputedStyle(e).backgroundColor);
    const toggle = page.getByRole("checkbox", { name: "Glass effect", exact: true });
    await expect(toggle).not.toBeChecked();
    await toggle.check();
    await expect(page.locator("html")).toHaveAttribute("data-glass", "true");
    const expectSharedPalette = async () => {
      const tokens = await page.locator("html").evaluate(element => {
        const style = getComputedStyle(element);
        return [
          ["--fg", "--text", "--m-fg"],
          ["--body", "--text-soft", "--m-body"],
          ["--panel", "--card", "--m-panel"],
          ["--line", "--border", "--m-line"],
        ].map(names => names.map(name => style.getPropertyValue(name).trim()));
      });
      for (const values of tokens) {
        expect(values[0]).not.toBe("");
        expect(new Set(values).size).toBe(1);
      }
    };
    await expectSharedPalette();
    await expect(page.getByRole("slider", { name: "Green tint" })).toHaveCount(0);
    await expect(page.getByRole("slider", { name: "Translucency" })).toBeDisabled();
    await expect(page.getByText("Background transparency requires the updated Mac app.")).toBeVisible();
    await page.screenshot({ path: "/tmp/duckterm-glass-settings-dark.png" });
    await theme.selectOption("light");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect(toggle).toBeChecked();
    await expectSharedPalette();
    await page.screenshot({ path: "/tmp/duckterm-glass-settings-light.png" });
    await page.reload();
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await expect(toggle).toBeChecked();
    await theme.selectOption("dark");
    await toggle.uncheck();
    await expect(page.locator("body")).toHaveCSS("background-color", background);
    await expect(page.getByRole("slider", { name: "Green tint" })).toHaveCount(0);
  } finally { await apiDelete(`/sessions/${String(launched.body.session_key)}`); }
});

test("native glass changes the live terminal fill without reconnecting and restores the opaque background", async ({ page }) => {
  await page.addInitScript(() => {
    (window as unknown as { __rubbertermDesktop: unknown }).__rubbertermDesktop = { currentTarget: "local", targets: [], canSetWindowAppearance: true };
    (window as unknown as { webkit: unknown }).webkit = { messageHandlers: { windowAppearance: { postMessage: async (message: { enabled: boolean }) => ({ enabled: message.enabled, reduceTransparency: false }) } } };
  });
  const launched = await apiPost("/sessions/launch", { command: "sh -c 'printf \"Glass live terminal\\n\"; exec cat'", cwd: "/tmp", name: "Glass transparency review", in_terminal: false, test: true });
  expect(launched.status).toBe(200);
  let connections = 0;
  page.on("websocket", socket => { if (socket.url().includes("/terminal")) connections++; });
  try {
    await page.goto(base());
    await page.locator(".rd-row-click", { hasText: "Glass transparency review" }).click();
    const viewport = page.locator(".rd-terminal-slot:visible .xterm-viewport");
    await expect(viewport).toBeVisible();
    const opaque = await viewport.evaluate(e => getComputedStyle(e).backgroundColor);
    const before = connections;
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    const toggle = page.getByRole("checkbox", { name: "Glass effect", exact: true });
    await toggle.check();
    const slider = page.getByRole("slider", { name: "Translucency" });
    await expect(slider).toBeEnabled();
    await slider.fill("80");
    await expect(viewport).toHaveCSS("background-color", /rgba\(.+, 0\.52\d*\)/);
    await expect(page.locator(".rd-terminal-pane:visible")).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    await toggle.uncheck();
    await expect(viewport).toHaveCSS("background-color", opaque);
    expect(connections).toBe(before);
  } finally { await apiDelete(`/sessions/${String(launched.body.session_key)}`); }
});
