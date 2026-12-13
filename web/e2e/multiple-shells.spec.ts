import { expect, test } from "@playwright/test";
import { api, apiPost, apiDelete, base } from "./helpers";

test("shell tabs isolate drafts and running commands through rename, collapse, reload and close", async ({ page }) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const result = await apiPost("/sessions/launch", { command: "cat", cwd: "/tmp", name: "Multiple shell review", in_terminal: false, test: true });
  expect(result.status).toBe(200);
  const key = String(result.body.session_key), root = `/sessions/${key}/shell`;
  try {
    await page.goto(base());
    await page.locator(".rd-row-name", { hasText: "Multiple shell review" }).click();
    await page.locator("#rd-shell-toggle button").click();
    const shell = page.getByRole("region", { name: "Session shell" });
    await expect(shell.getByRole("tab", { name: "Shell 1", exact: true })).toBeVisible();
    await expect(shell.locator(".xterm-rows")).toContainText(/\S/);
    await shell.locator(".xterm-helper-textarea").focus();
    await page.keyboard.type("DRAFT_IN_FIRST");
    await expect(shell.locator(".xterm-rows")).toContainText("DRAFT_IN_FIRST");
    await shell.getByRole("button", { name: "New shell", exact: true }).click();
    await expect(shell.getByRole("tab", { name: "Shell 2", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(shell.locator(".xterm-rows")).toContainText(/\S/);
    await shell.locator(".xterm-helper-textarea").focus();
    await page.keyboard.type("sleep 120\n");
    await expect(shell.locator(".rd-shell-footer")).toContainText("sleep", { timeout: 10000 });
    await shell.getByRole("tab", { name: "Shell 2", exact: true }).dblclick();
    await shell.getByRole("textbox", { name: "Shell name" }).fill("Server");
    await shell.getByRole("textbox", { name: "Shell name" }).press("Enter");
    await expect(shell.getByRole("tab", { name: "Server", exact: true })).toBeVisible();
    await shell.getByRole("button", { name: "New shell", exact: true }).click();
    await expect(shell.getByRole("tab")).toHaveCount(3);
    await shell.getByRole("tab", { name: "Shell 1", exact: true }).click();
    await expect(shell.locator(".xterm-rows")).toContainText("DRAFT_IN_FIRST");
    await shell.getByRole("button", { name: "Collapse shells" }).click();
    await expect(page.locator(".rd-shell-collapsed")).toContainText("3 shells");
    await expect(page.locator(".rd-shell-collapsed")).toContainText("1 running");
    await page.getByRole("button", { name: "Expand", exact: true }).click();
    await page.reload();
    await expect(shell.getByRole("tab", { name: "Shell 1", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(shell.locator(".xterm-rows")).toContainText("DRAFT_IN_FIRST");
    for (const theme of ["dark", "light"] as const) {
      await page.emulateMedia({ colorScheme: theme });
      if (process.env.SHELL_SCREENSHOTS) await page.screenshot({ path: `/tmp/multiple-shells-${theme}.png` });
    }
    await shell.getByRole("button", { name: "Close Server", exact: true }).click();
    const confirm = page.getByRole("dialog", { name: "Close Server?" });
    await expect(confirm.locator("code")).toHaveText("sleep");
    await confirm.getByRole("button", { name: "Keep open" }).click();
    expect((await (await api(root)).json()).shells).toHaveLength(3);
    await shell.getByRole("button", { name: "Close Server", exact: true }).click();
    await confirm.getByRole("button", { name: "Close shell", exact: true }).click();
    await expect(shell.getByRole("tab")).toHaveCount(2);
    await expect(shell.locator(".xterm-rows")).toContainText("DRAFT_IN_FIRST");
    await page.setViewportSize({ width: 1040, height: 900 });
    const header = await shell.locator("header").boundingBox(), add = await shell.getByRole("button", { name: "New shell", exact: true }).boundingBox();
    expect(add!.x + add!.width).toBeLessThanOrEqual(header!.x + header!.width);
    if (process.env.SHELL_SCREENSHOTS) await page.screenshot({ path: "/tmp/multiple-shells-narrow.png" });
  } finally { await apiPost(`/sessions/${key}/stop`); await apiDelete(`/sessions/${key}`); }
});
