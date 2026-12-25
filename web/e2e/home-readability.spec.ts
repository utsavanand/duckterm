import { test, expect } from "@playwright/test";

for (const width of [900, 1440]) {
  test(`Home subtitles and Pulse titles are not clipped at ${width}px`, async ({ page }) => {
    const title = "Guide, onboarding and security brought together for the whole workspace to review";
    await page.route("**/home/pulse", route => route.fulfill({ json: { events: [
      { kind: "artifact", at: Date.now(), title, name: "example-agent", count: 1 },
    ] } }));
    await page.setViewportSize({ width, height: 800 });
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
    await page.screenshot({ path: `/private/tmp/home-fixed-${width}.png`, fullPage: true });
  });
}
