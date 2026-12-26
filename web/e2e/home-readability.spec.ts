import { test, expect } from "@playwright/test";

for (const [width, height] of [[900, 800], [1440, 900], [1920, 1200]]) {
  test(`Home subtitles and Pulse titles are not clipped at ${width}px`, async ({ page }, testInfo) => {
    const title = "Guide, onboarding and security brought together for the whole workspace to review";
    await page.route("**/home/pulse", route => route.fulfill({ json: { events: [
      { kind: "artifact", at: Date.now(), title, name: "example-agent", count: 1 },
    ] } }));
    await page.setViewportSize({ width, height });
    await page.goto("/");
    const subtitles = page.locator(".rd-home-nav-sub");
    await expect(subtitles).toHaveCount(2);
    await expect.poll(async () => subtitles.evaluateAll(items => items.every(item => {
      const nav = item.closest(".rd-home-nav")!;
      const body = nav.parentElement!;
      return item.clientHeight >= item.scrollHeight && nav.scrollHeight <= body.clientHeight + 1;
    }))).toBe(true);
    const pulse = page.locator(".rd-home-pulse-title").filter({ hasText: title });
    await pulse.scrollIntoViewIfNeeded();
    await expect(pulse).toBeVisible();
    expect(await pulse.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    const layer = page.locator(".rd-home-layer");
    expect(await layer.evaluate(el => el.scrollHeight <= el.clientHeight + 2)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`home-${width}x${height}.png`) });
    if (width === 900) {
      await page.getByRole("button", { name: "Edit layout", exact: true }).click();
      const card = page.locator(".rd-home-w-teams");
      const handle = page.getByRole("button", { name: "Move Teams", exact: true });
      const box = (await handle.boundingBox())!;
      const firstRow = await page.locator(".rd-home-grid").evaluate(el => parseFloat(getComputedStyle(el).gridTemplateRows));
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + firstRow + 1, { steps: 5 });
      await page.mouse.up();
      await expect.poll(() => card.evaluate(el => (el as HTMLElement).style.gridRowStart)).toBe("2");
      await page.getByRole("button", { name: "Reset layout", exact: true }).click();
      await page.getByRole("button", { name: "Done", exact: true }).click();
    }
  });
}
