import { test as base, type Page, type Response } from "@playwright/test";

export * from "@playwright/test";

// The dashboard opens on Home, which covers the sidebar and terminal the other
// specs drive. They leave it the way the owner does, with the Home button.
// Specs about Home itself import from @playwright/test instead.
async function leaveHome(page: Page, edition: Promise<Response | null>) {
  if (new URL(page.url()).pathname !== "/") return;
  // Without a feature list there is no Home, and waiting for one would outlast
  // what the spec is looking at (the "Feature list unavailable" toast).
  if (!(await edition)?.ok()) return;
  const button = page.getByRole("button", { name: "Home", exact: true });
  try {
    await button.waitFor({ timeout: 5_000 });
  } catch {
    return; // an edition without Home
  }
  // A dialog the page opens on load (New Session from the desktop app) sits
  // above Home; the spec works in it and Home waits underneath.
  if (await button.getAttribute("aria-pressed") === "true") await button.click({ timeout: 2_000 }).catch(() => undefined);
}

export const test = base.extend({
  page: async ({ page }, run) => {
    const goto = page.goto.bind(page), reload = page.reload.bind(page);
    const edition = () => page.waitForResponse(r => new URL(r.url()).pathname === "/edition", { timeout: 10_000 }).catch(() => null);
    page.goto = (async (...args: Parameters<Page["goto"]>) => {
      const read = edition();
      const response = await goto(...args);
      await leaveHome(page, read);
      return response;
    }) as Page["goto"];
    page.reload = (async (...args: Parameters<Page["reload"]>) => {
      const read = edition();
      const response = await reload(...args);
      await leaveHome(page, read);
      return response;
    }) as Page["reload"];
    await run(page);
  },
});
