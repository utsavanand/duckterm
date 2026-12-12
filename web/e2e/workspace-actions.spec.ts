import { expect, test } from "@playwright/test";
import { apiDelete, apiPost, expandFolder, seedSession, workspaceHeader } from "./helpers";

test("compact workspace rows reveal stable actions on hover and keyboard focus", async ({ page }) => {
  const suffix = Date.now();
  const folder = `Workspace action review ${suffix}`;
  const key = `workspace-action-review-${suffix}`;
  await seedSession(key, { name: "UI review", group: folder });
  await apiPost("/folders", { name: `${folder}/Empty child` });
  try {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/");
    const header = workspaceHeader(page, folder);
    await expect(header).toBeVisible();
    await header.scrollIntoViewIfNeeded();
    await page.mouse.move(1000, 700);
    const actions = header.locator(".rd-workspace-actions");
    await expect(actions).toBeHidden();
    const before = await header.locator(".rd-group-name").boundingBox();
    const height = (await header.boundingBox())!.height;
    expect(height).toBeLessThanOrEqual(44);
    await header.hover();
    await expect(actions).toBeVisible();
    await expect(actions.locator("button")).toHaveCount(2);
    expect(await header.locator(".rd-group-name").boundingBox()).toEqual(before);
    expect((await header.boundingBox())!.height).toBe(height);
    await page.mouse.move(1000, 700);
    await header.locator(".rd-group-name").focus();
    await expect(actions).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(header.locator(".rd-group-add")).toBeFocused();
    await page.keyboard.press("Tab");
    const more = header.getByRole("button", { name: `Actions for ${folder}`, exact: true });
    await expect(more).toBeFocused();
    await page.keyboard.press("Enter");
    const menu = page.getByRole("menu", { name: `Actions for ${folder}`, exact: true });
    await expect(menu).toBeVisible();
    await expect(actions).toBeVisible();
    await page.keyboard.press("ArrowDown");
    await expect(menu.getByRole("menuitem", { name: "Interactions", exact: true })).toBeFocused();
    await page.keyboard.press("End");
    await expect(menu.getByRole("menuitem", { name: "Delete workspace…", exact: true })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(menu).toHaveCount(0);
    await expect(more).toBeFocused();
    await expandFolder(page, folder);
    for (const theme of ["dark", "light"] as const) {
      await page.emulateMedia({ colorScheme: theme });
      await header.locator(".rd-group-name").focus();
      await more.click();
      const rect = (await menu.boundingBox())!;
      expect(rect.y + rect.height).toBeLessThanOrEqual(800);
      expect(rect.x).toBeGreaterThanOrEqual(0);
      await page.screenshot({ path: `/tmp/workspace-hover-${theme}.png` });
      await page.mouse.click(1100, 600);
      await expect(menu).toHaveCount(0);
    }
    await page.setViewportSize({ width: 900, height: 700 });
    await header.locator(".rd-group-name").focus();
    await more.click();
    await expect(menu).toBeVisible();
    await page.screenshot({ path: "/tmp/workspace-hover-narrow.png" });
    await page.keyboard.press("Escape");
    await expect(header.locator(".rd-group-count")).toHaveText("1");
  } finally {
    await apiDelete(`/sessions/${key}`);
    await apiDelete(`/folders/${encodeURIComponent(folder)}`);
  }
});
