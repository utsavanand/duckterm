import { expect, test, type Route } from "@playwright/test";
import { apiDelete, base, seedSession } from "./helpers";

// #574: the Mac web view drops a question after 60 s with no reply, and the
// chat waits for the answer the server saves. Each mode checks one way out:
// late (the saved answer shows once), leave (hiding the page stops the
// checks), and down, 403 and 503 (fail at once, no checks).
for (const surface of ["Home", "Oracle"]) for (const mode of ["late", "leave", "down", "403", "503"]) {
  test(`${surface}: a dropped question, ${mode}`, async ({ page }) => {
    const key = await seedSession(`ask-fallback-${Date.now()}`, { name: "Ask fallback", test: true });
    const question = "Isolated late question";
    let post: Route | undefined, writes = 0, reads = 0, answer = false, sent = 0;
    try {
      await page.clock.install();
      await page.route("**/edition", async r => {
        const d = await (await r.fetch()).json();
        d.features = [...d.features.filter((f: string) => f !== "oracle_messages"), "home"];
        await r.fulfill({ json: d });
      });
      await page.route("**/oracle/chat", async r => {
        reads++;
        await r.fulfill({ json: { messages: answer ? [{ q: question, a: "Unique saved answer", at: sent + 70_000 }] : [] } });
      });
      await page.route("**/fleet/ask", async r => {
        writes++;
        post = r;
        if (mode === "down") await r.abort("connectionrefused");
        else if (mode === "403" || mode === "503") await r.fulfill({ status: Number(mode), json: { error: "Request refused" } });
      });
      await page.goto(base());
      if (surface === "Oracle") await page.getByRole("button", { name: "Oracle", exact: true }).click();
      const box = page.getByRole("textbox", { name: surface === "Home" ? "Ask about your work" : "Message Oracle", exact: true });
      await expect(box).toBeVisible();
      await box.fill(question);
      sent = await page.evaluate(() => Date.now());
      await box.press("Enter");
      await expect.poll(() => writes).toBe(1);

      if (mode === "late" || mode === "leave") {
        await page.clock.fastForward(60_000);
        await post!.abort("failed");
        await page.clock.fastForward(5_100);
        await expect.poll(() => reads).toBeGreaterThan(1);
        if (mode === "late") {
          answer = true;
          await page.clock.fastForward(5_100);
          await expect(page.getByText("Unique saved answer", { exact: true })).toHaveCount(1);
          await page.clock.fastForward(20_000);
          await expect(page.getByText("Unique saved answer", { exact: true })).toHaveCount(1);
        } else {
          await page.getByRole("button", { name: surface, exact: true }).click();
          await expect(box).toBeHidden();
          const before = reads;
          await page.clock.fastForward(60_000);
          expect(reads).toBe(before);
        }
      } else {
        await expect(page.getByRole("alert").filter({ hasText: mode === "down" ? /fetch|failed/i : "Request refused" })).toBeVisible();
        const before = reads;
        await page.clock.fastForward(90_000);
        expect(reads).toBe(before);
      }
      expect(writes).toBe(1);
    } finally {
      await apiDelete(`/sessions/${key}`);
    }
  });
}
