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

for (const [y, h] of [[12, 1], [11, 2], [16, 1]]) {
  test(`navigation fits a custom layout at row ${y + 1} spanning ${h}`, async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 800 });
    await page.route("**/layouts/home", route => route.fulfill({ json: {
      revision: "fixture", instances: [{ id: "teams", type: "teams", slot: "home", position: 0,
        params: { x: 0, y, w: 3, h } }],
    } }));
    await page.goto("/");
    // Initial default layout can briefly contain one navigation card before
    // feature discovery adds Autopilot. Wait for the actual fixture position.
    await expect(page.locator(".rd-home-w-teams")).toHaveCSS("grid-row-start", String(y + 1));
    await expect(page.getByRole("button", { name: "Edit layout", exact: true })).toBeEnabled();
    const nav = page.locator(".rd-home-nav");
    await expect(nav).toHaveCount(1);
    await nav.scrollIntoViewIfNeeded();
    const fits = () => nav.evaluate(el => el.scrollHeight <= el.parentElement!.clientHeight + 1);
    await expect.poll(fits).toBe(true);
    // Content can grow after the initial layout (counts, names or translations).
    await nav.locator(".rd-home-nav-sub").evaluate(el => { el.textContent = "Long workspace information ".repeat(12); });
    await expect.poll(fits).toBe(true);
    expect(await page.locator(".rd-home-layer").evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
  });
}

for (const width of [700, 390]) {
  test(`Home cards stay separate across the ${width}px breakpoint transition`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/");
    const grid = page.locator(".rd-home-grid");
    await expect.poll(() => grid.evaluate(el => (el as HTMLElement).style.gridTemplateRows)).not.toBe("");
    await page.setViewportSize({ width, height: 800 });
    await expect.poll(() => grid.evaluate(el => (el as HTMLElement).style.gridTemplateRows)).toBe("");
    await expect.poll(() => page.locator(".rd-home-widget").evaluateAll(cards => {
      const rects = cards.map(card => card.getBoundingClientRect());
      return rects.every((a, i) => rects.slice(i + 1).every(b =>
        a.bottom <= b.top + 1 || b.bottom <= a.top + 1 || a.right <= b.left + 1 || b.right <= a.left + 1));
    })).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`home-narrow-${width}.png`), fullPage: true });
    const teams = page.locator(".rd-home-w-teams");
    await teams.scrollIntoViewIfNeeded();
    const box = (await teams.boundingBox())!;
    await page.mouse.click(box.x + box.width / 2, box.y + box.height - 5);
    await expect(page.locator(".rd-home-grid")).not.toBeVisible();
    await page.goto("/");
    await page.setViewportSize({ width: 1440, height: 900 });
    await expect.poll(() => grid.evaluate(el => (el as HTMLElement).style.gridTemplateRows)).not.toBe("");
  });
}
