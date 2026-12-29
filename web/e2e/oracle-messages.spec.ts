import { expect, test } from "./test";
import { apiPost, base, postEvent, seedSession } from "./helpers";

// Ask Oracle telling one agent something, through the real server and inbox.
test("Ask Oracle sends to one agent after the owner confirms, and asks when unsure", async ({ page }) => {
  const folder = `OracleMsg-${Date.now()}`;
  const credentials: Record<string, string> = {};
  for (const name of ["release-dev", "main-dev", "main-dev-2"]) {
    // Oracle only messages real agents; test sessions stay out of its roster.
    const key = await seedSession(`${folder}-${name}`, { name, group: folder, test: false });
    await postEvent({ event_type: "Stop", session_key: key, test: false });
    credentials[name] = String((await apiPost(`/sessions/${key}/collaboration`, { root: folder })).body.token);
  }
  const inbox = async (name: string) =>
    ((await (await fetch(`${base()}/api/v1/session/inbox`, { headers: { Authorization: `Bearer ${credentials[name]}` } })).json()) as { messages: { question: string }[] }).messages.map(m => m.question);

  await page.goto(base());
  await page.locator(".rd-topbar").getByRole("button", { name: /^Fleet monitor/ }).click();
  const box = page.getByLabel("Message Oracle");

  // The model chose the recipient, so nothing goes out before the owner's click.
  await box.fill("Tell release-dev to hold #470 until QA passes");
  await box.press("Enter");
  const card = page.getByRole("group", { name: "Message to release-dev" });
  await expect(card).toContainText("hold #470 until QA passes");
  expect(await inbox("release-dev")).toEqual([]);
  await card.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Sent to release-dev:", { exact: false })).toBeVisible();
  expect(await inbox("release-dev")).toEqual(["hold #470 until QA passes"]);

  await box.fill("tell main-dev to rebase on main");
  await box.press("Enter");
  const which = page.getByRole("group", { name: "Which agent did you mean?" });
  await which.getByRole("button", { name: /main-dev-2/ }).click();
  expect(await inbox("main-dev-2")).toEqual([]);
  await page.getByRole("group", { name: "Message to main-dev-2" }).getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Sent to main-dev-2:", { exact: false })).toBeVisible();
  expect(await inbox("main-dev-2")).toContain("rebase on main");
  expect(await inbox("main-dev")).toEqual([]);
});


// Agents' self-descriptions reach the model that writes the text (security review of #544).
test("a Send card keeps the owner's words above it and marks text Oracle reworded", async ({ page }) => {
  const agent = { id: "rel", name: "release-dev", folder: "Duckterm/leadership" };
  await page.route("**/fleet/ask", route => route.fulfill({ json: { plan: { ...agent, text: "Please hold PR #470 until QA has passed, and don't merge it yet." } } }));
  await page.goto(base());
  await page.locator(".rd-topbar").getByRole("button", { name: /^Fleet monitor/ }).click();
  const box = page.getByLabel("Message Oracle");
  await box.fill("get release-dev to hold 470");
  await box.press("Enter");
  const card = page.getByRole("group", { name: "Message to release-dev" });
  await expect(card.getByText("Oracle's wording, not yours. Check it before sending.")).toBeVisible();
  await expect(page.locator(".rd-oracle-q").filter({ hasText: "get release-dev to hold 470" })).toBeVisible();
  if (process.env.SEND_CARD_SHOTS) {
    for (const scheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: scheme });
      await page.waitForTimeout(300);
      await page.locator(".rd-oracle").screenshot({ path: `${process.env.SEND_CARD_SHOTS}/real-${scheme}.png` });
    }
  }
});

test("Oracle inbox replies render literally without fetching embedded images", async ({ page }) => {
  const imageURL = "https://example.invalid/oracle-inbox-image-probe";
  const answer = `<img src="${imageURL}">\n**literal reply**`;
  const imageRequests: string[] = [];
  page.on("request", request => { if (request.url() === imageURL) imageRequests.push(request.url()); });
  await page.route(imageURL, route => route.abort());
  await page.route("**/oracle/chat", route => route.fulfill({ json: { messages: [{
    q: "Ask QA", a: "Sent", at: 1, key: "q-safe-reply", to: "main-qa",
    reply: { status: "answered", answer, answered_at: 2 },
  }] } }));
  await page.goto(base());
  await page.locator(".rd-topbar").getByRole("button", { name: /^Fleet monitor/ }).click();
  const reply = page.locator(".rd-oracle-a").filter({ hasText: "literal reply" });
  await expect(reply).toHaveText(answer);
  await expect(reply.locator("img, strong")).toHaveCount(0);
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  expect(imageRequests).toEqual([]);
});
