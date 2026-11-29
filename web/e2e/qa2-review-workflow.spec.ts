import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { apiDelete, apiPatch, apiPost, base, expandFolder } from "./helpers";

// Real local Git/diff/viewed state; synthetic AI and GitHub responses.
function git(cwd: string, ...args: string[]): string {
  return execFileSync("git", ["-c", "user.email=qa@duckterm.local", "-c", "user.name=QA", "-c", "commit.gpgsign=false", ...args], { cwd, encoding: "utf8" }).trim();
}

test("QA review workflow preserves removed-line notes and handles a GitHub refusal", async ({ page }) => {
  test.setTimeout(60000);
  await page.emulateMedia({ colorScheme: "dark" });
  const root = realpathSync(mkdtempSync(join(tmpdir(), "duckterm-rv2-chat-")));
  const origin = join(root, "origin.git"), work = join(root, "work");
  git(root, "init", "-q", "--bare", origin);
  git(root, "init", "-q", "-b", "main", work);
  writeFileSync(join(work, "README.md"), "base\n");
  git(work, "add", "README.md");
  git(work, "commit", "-q", "-m", "initial");
  git(work, "remote", "add", "origin", origin);
  git(work, "push", "-q", "-u", "origin", "main");
  git(work, "checkout", "-q", "-b", "duckterm/e2e-chat");
  writeFileSync(join(work, "feature.py"), "def feature():\n    return 1\n");
  writeFileSync(join(work, "README.md"), "replacement\n");
  git(work, "add", "feature.py", "README.md");
  git(work, "commit", "-q", "-m", "add feature");
  git(work, "push", "-q", "-u", "origin", "duckterm/e2e-chat");
  const folder = `Review chat ${Date.now()}`;
  let key = "";
  try {
    const launched = await apiPost("/sessions/launch", { command: "sh -c 'exec cat'", cwd: work, runtime: "generic", name: "chat-layout-agent", in_terminal: false, test: true });
    expect(launched.status).toBe(200);
    key = String(launched.body.session_key);
    await apiPatch(`/sessions/${key}`, { group: folder });
    const reviewPath = `/review/${encodeURIComponent(work)}/${encodeURIComponent("duckterm/e2e-chat")}`;
    await page.route("**/edition", async route => { const r = await route.fetch(), d = await r.json(); if (!d.features.includes("review_v2")) d.features.push("review_v2"); await route.fulfill({ response: r, json: d }); });
    let asks = 0;
    const reviews: Record<string, unknown>[] = [];
    await page.route(`**${reviewPath}`, async route => {
      const response = await route.fetch(); const data = await response.json();
      data.github = "qa/review-fixture";
      data.pr = { number: 9, title: "QA synthetic review", state: "open", draft: false, author: "qa", url: "https://example.test/pr/9" };
      await route.fulfill({ response, json: data });
    });
    await page.route(`**${reviewPath}/chat`, route => route.fulfill({ json: { messages: [], suggestions: [] } }));
    await page.route(`**${reviewPath}/cards`, route => route.fulfill({ json: { head_sha: "x", stale: false, running: false, cards: [] } }));
    await page.route(`**${reviewPath}/ask`, async route => {
      asks++; expect(route.request().postDataJSON().hunk).toContain("-base");
      expect(route.request().postDataJSON().hunk).not.toContain("+replacement");
      await route.fulfill({ json: { q: "Explain", a: "This removes the old contract.", citations: [], hunk: null, files: [], at: 1 } });
    });
    await page.route(`**${reviewPath}/github-review`, async route => {
      reviews.push(route.request().postDataJSON());
      await route.fulfill({ status: reviews.length === 1 ? 502 : 200, json: reviews.length === 1 ? { error: "synthetic GitHub refusal" } : { id: 1, url: "https://example.test/review/1", state: "CHANGES_REQUESTED", comments: 1 } });
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(base()); await expandFolder(page, folder);
    await page.locator(".rd-row-name", { hasText: "chat-layout-agent" }).click();
    await page.getByRole("button", { name: "PRs", exact: true }).click();
    await page.getByRole("region", { name: "Pull requests" }).getByRole("row").filter({ hasText: "duckterm/e2e-chat" }).getByRole("button", { name: "Review", exact: true }).click();
    const workspace = page.getByRole("region", { name: "Review workspace" });
    for (const label of [/Map/, /Changes/, /Release readiness/, /History/, /Files/]) {
      await workspace.getByRole("tab", { name: label }).click();
      await expect(workspace.getByRole("tab", { name: label })).toHaveAttribute("aria-selected", "true");
    }
    await workspace.getByRole("navigation", { name: "Changed files" }).getByRole("button", { name: /README.md/ }).click();
    await workspace.locator(".rv2-filebar").getByRole("button", { name: /^Viewed/ }).click();
    await expect(workspace.locator(".rv2-filebar").getByRole("button", { name: /^Viewed/ })).toHaveAttribute("aria-pressed", "true");
    await workspace.locator(".rv2-table tr.del button").click();
    const ask = workspace.getByRole("textbox", { name: "Question about the selected lines" });
    await ask.fill("Explain"); await ask.press("Enter");
    await expect(workspace.getByText("This removes the old contract.")).toBeVisible();
    expect(asks).toBe(1);
    await workspace.getByRole("button", { name: "Note for the author", exact: true }).click();
    const note = workspace.getByRole("textbox", { name: "Note for the author" });
    await note.fill("Retain the original contract"); await note.press("Enter");
    await workspace.getByRole("button", { name: "Request changes · 1 note" }).click();
    await page.getByRole("button", { name: "Post as review" }).click();
    await expect(page.getByRole("alert")).toContainText("synthetic GitHub refusal");
    await expect(page.getByRole("list", { name: "Line comments" })).toContainText("README.md:1 Retain the original contract");
    expect(reviews).toHaveLength(1);
    await page.getByRole("button", { name: "Post as review" }).click();
    await expect(page.getByText("Changes requested on GitHub with 1 line comment.")).toBeVisible();
    expect(reviews).toHaveLength(2);
    expect(reviews[1]).toMatchObject({ event: "REQUEST_CHANGES", notes: [{ path: "README.md", from: 1, to: 1, side: "LEFT", text: "Retain the original contract" }] });
    await page.screenshot({ path: "/private/tmp/qa2-batch-20261129/588-review-flow.png" });
  } finally {
    if (key) { await apiPost(`/sessions/${key}/stop`); await apiDelete(`/sessions/${key}`); }
    await apiDelete(`/folders/${encodeURIComponent(folder)}`);
    rmSync(root, { recursive: true, force: true });
  }
});
