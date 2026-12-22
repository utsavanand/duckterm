import { expect, test } from "@playwright/test";
import { apiDelete, base, seedSession } from "./helpers";

for (const savedComment of [false, true]) test(`selecting a word keeps only that word selected (saved comment: ${savedComment})`, async ({ page }) => {
  const key = await seedSession(`selection-review-${savedComment}`, { name: "Selection review", runtime: "codex", test: true });
  try {
    await page.route(`**/sessions/${key}/messages`, route => route.fulfill({ json: { messages: [
      { id: 1, role: "assistant", message_key: "reply", blocks: [{ type: "text", text: "Select **word** in this reply.\n\nThe rest of this response must stay unselected.\n\n- Another paragraph\n- Last line" }] },
    ] } }));
    await page.route(`**/sessions/${key}/annotations`, route => route.fulfill({ json: { annotations: savedComment ? [
      { id: "note", quote: "word", note: "Existing comment", created_at: 1, message_key: "reply" },
    ] : [] } }));
    await page.goto(base());
    await page.locator(".rd-row-name", { hasText: "Selection review" }).click();
    await page.getByRole("button", { name: "Messages", exact: true }).click();
    const word = page.locator(".rd-msg-text strong");
    await expect(word).toHaveText("word");
    await word.dblclick();
    await expect(page.locator(".rd-annotate-quote")).toHaveText("“word”");
    await expect.poll(() => page.evaluate(() => String(getSelection()))).toBe("word");
    await page.mouse.move(5, 5);
    await expect.poll(() => page.evaluate(() => String(getSelection()))).toBe("word");
    // A drag spanning inline markup must keep exactly its endpoints too.
    const endpoints = await page.locator(".rd-msg-text p").first().evaluate(el => {
      const range = document.createRange();
      range.setStart(el.firstChild!, 0);
      range.setEnd(el.querySelector("strong")!.firstChild!, 0);
      const start = range.getClientRects()[0];
      const word = el.querySelector("strong")!.getBoundingClientRect();
      return { x1: start.left + 1, y: start.top + start.height / 2, x2: word.right - 1 };
    });
    await page.mouse.move(endpoints.x1, endpoints.y);
    await page.mouse.down();
    await page.mouse.move(endpoints.x2, endpoints.y, { steps: 12 });
    await page.mouse.up();
    await expect(page.locator(".rd-annotate-quote")).toHaveText("“Select word”");
    await expect.poll(() => page.evaluate(() => String(getSelection()))).toBe("Select word");
    // Commenting still works when the owner chooses to focus its input.
    const input = page.locator(".rd-annotate-pop textarea");
    await input.fill("Explain only this selection");
    await expect(input).toHaveValue("Explain only this selection");
    await expect(page.locator(".rd-annotate-quote")).toHaveText("“Select word”");
    await input.press("Escape");
    await expect(page.locator(".rd-annotate-pop")).toHaveCount(0);
  } finally { await apiDelete(`/sessions/${key}`); }
});
