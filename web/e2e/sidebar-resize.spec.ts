import { expect, test } from "@playwright/test";
import { apiDelete, base, expandFolder, seedSession } from "./helpers";

test.use({ viewport: { width: 1440, height: 900 } });

test("the Agents panel drags to 45%, shows long nested names, persists and resets", async ({ page }, testInfo) => {
  const folder = "Resize review/Platform/Sidebar";
  const keys = ["resize-root", "resize-fork", "resize-fork-fork"];
  const longName = "migrate-checkpoint-storage-to-the-new-schema-and-backfill";
  try {
    await seedSession(keys[0], { name: "Resize coordinator", group: folder, test: true });
    await seedSession(keys[1], { name: "Resize reviewer", group: folder, parent_session_key: keys[0], test: true });
    await seedSession(keys[2], { name: longName, group: folder, parent_session_key: keys[1], test: true });
    await page.goto(base());
    await expandFolder(page, folder);
    const agents = page.locator(".rd-agents");
    const handle = page.getByRole("separator", { name: "Resize Agents panel" });
    const terminal = page.locator(".rd-terminal-pane");
    const name = page.locator(`[data-session-key="${keys[2]}"] .rd-row-name`);
    const agentsWidth = async () => Math.round((await agents.boundingBox())!.width);
    const nameClipped = () => name.evaluate(el => el.scrollWidth > el.clientWidth);
    await expect(name).toBeVisible();
    expect(await agentsWidth()).toBe(264);
    expect(await nameClipped()).toBe(true);
    await expect(handle).toHaveAttribute("aria-valuemax", "720");
    const terminalBefore = (await terminal.boundingBox())!.width;
    await page.screenshot({ path: testInfo.outputPath("sidebar-default.png") });

    const box = (await handle.boundingBox())!;
    const grab = box.x + box.width / 2;
    await page.mouse.move(grab, box.y + 200);
    await page.mouse.down();
    await page.mouse.move(grab + 648 - 264, box.y + 200, { steps: 12 });
    await page.mouse.up();
    await expect.poll(agentsWidth).toBe(648);
    await expect(handle).toHaveAttribute("aria-valuenow", "648");
    expect(await nameClipped()).toBe(false);
    await expect(name).toHaveText(longName);
    expect((await terminal.boundingBox())!.width).toBeLessThan(terminalBefore - 350);
    await page.screenshot({ path: testInfo.outputPath("sidebar-45.png") });

    const dragged = await agentsWidth();
    await page.reload();
    await expandFolder(page, folder);
    await expect(name).toBeVisible();
    await expect.poll(agentsWidth).toBe(dragged);

    await handle.dblclick();
    await expect.poll(agentsWidth).toBe(264);
    await expect(handle).toHaveAttribute("aria-valuenow", "264");
    expect(await page.evaluate(() => localStorage.getItem("rd.agentsWidth"))).toBeNull();

    await handle.focus();
    await page.keyboard.press("ArrowRight");
    await expect.poll(agentsWidth).toBe(280);

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(handle).toBeHidden();
  } finally {
    for (const key of keys.reverse()) await apiDelete(`/sessions/${key}`);
    for (const path of [folder, "Resize review/Platform", "Resize review"]) await apiDelete(`/folders/${encodeURIComponent(path)}`);
  }
});
