import { expect, test } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { api, apiDelete, seedSession } from "./helpers";

for (const width of [1280, 390]) {
  test(`idle stopping stays silent and resumes explicitly at ${width}px`, async ({ page }) => {
    const key = `e2e-idle-pulse-${width}`;
    await seedSession(key, { name: "agends-md", runtime: "codex", launched: true, test: true });
    let resumes = 0;
    try {
      await page.route("**/edition", async route => {
        const response = await route.fetch();
        const edition = await response.json();
        await route.fulfill({ json: { ...edition, features: [...edition.features, "home"] } });
      });
      await page.route("**/layouts/home", route => route.fulfill({ json: {
        revision: "idle-stop-preview",
        instances: [{ id: "pulse", type: "pulse", slot: "home", position: 0, params: { x: 0, y: 0, w: 6, h: 7 } }],
      } }));
      await page.route("**/home/pulse", route => route.fulfill({ json: { events: [
        { kind: "idle_stop", at: Date.now() - 60000, title: "Stopped after 30 minutes idle", name: "agends-md", session_key: key, notice_id: "idle-notice", can_resume: true },
        { kind: "release", at: Date.now() - 3600000, title: "v0.4.225", repo: "duckterm" },
      ] } }));
      await page.route(`**/sessions/${key}/idle-stop/resume`, route => {
        expect(route.request().postDataJSON()).toEqual({ notice_id: "idle-notice" });
        resumes += 1;
        return route.fulfill({ json: { resumed: true } });
      });
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/");
      const pulse = page.getByRole("article", { name: "Pulse · 7 days" });
      await expect(pulse.getByText("Stopped after 30 minutes idle")).toBeVisible();
      await expect(pulse.getByRole("button", { name: "Resume", exact: true })).toBeVisible();
      expect(resumes).toBe(0);
      await expect(page.getByRole("dialog")).toHaveCount(0);
      const screenshots = process.env.RD_IDLE_SCREENSHOTS_DIR;
      if (screenshots) {
        mkdirSync(screenshots, { recursive: true });
        await page.screenshot({ path: join(screenshots, `pulse-${width}.png`) });
      }
      await pulse.getByRole("button", { name: "Resume", exact: true }).click();
      await expect.poll(() => resumes).toBe(1);
      if (width === 1280) {
        await page.locator(".rd-row-name").filter({ hasText: "agends-md" }).click({ button: "right" });
        const toggle = page.getByRole("menuitemcheckbox", { name: "Stop after 30 minutes idle" });
        await expect(toggle).toBeEnabled();
        await expect(toggle).not.toBeChecked();
        await toggle.click();
        await expect(toggle).toBeChecked();
        expect((await (await api(`/sessions/${key}/idle-stop`)).json()).enabled).toBe(true);
        await expect(page.getByRole("dialog")).toHaveCount(0);
        if (screenshots) await page.screenshot({ path: join(screenshots, "inline-control.png") });
      }
    } finally {
      await apiDelete(`/sessions/${key}`);
    }
  });
}
