import { expect, test } from "./test";
import { api, apiPost, base, fixtureHookIdentity } from "./helpers";

// The Messages view (structured-render foundation, step 1) renders a claude
// session's conversation as HTML from /sessions/:key/messages. This test seeds a
// fake transcript on disk and verifies the toggle renders its text + tool chips.

import { appendFileSync, mkdirSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

function seedTranscript(cwd: string): void {
  // Mirror Claude's JSONL: a project slug dir under ~/.claude/projects with the
  // cwd's non-alphanumerics turned to dashes.
  const slug = cwd.replace(/[^a-zA-Z0-9]/g, "-");
  const dir = join(homedir(), ".claude", "projects", slug);
  mkdirSync(dir, { recursive: true });
  const lines = [
    { type: "user", message: { role: "user", content: "tell me about this" } },
    {
      type: "assistant",
      message: {
        role: "assistant",
        content: [
          {
            type: "text",
            text: "## It is a **demo**\n\nWith a list:\n- one\n- two",
          },
        ],
      },
    },
    {
      type: "assistant",
      message: {
        role: "assistant",
        content: [{ type: "tool_use", name: "Bash", input: { command: "ls" } }],
      },
    },
  ];
  writeFileSync(
    join(dir, "seeded-session.jsonl"),
    lines.map((l) => JSON.stringify(l)).join("\n"),
  );
}

test("messages view renders structured conversation as HTML", async ({
  page,
}) => {
  // Use a real, stable cwd so the slug is predictable; seed a transcript there.
  const cwd = join(homedir(), "rd-msg-e2e");
  mkdirSync(cwd, { recursive: true });
  seedTranscript(cwd);

  const r = await apiPost("/sessions/launch", {
    command: "sh -c 'sleep 30'",
    cwd,
    name: "msg-agent",
    runtime: "claude-code", // so the messages endpoint reads the transcript
    in_terminal: false,
    test: true,
  });
  expect(r.status).toBe(200);
  await apiPost("/events", {
    ...(await fixtureHookIdentity(String(r.body.session_key))),
    event_type: "SessionStart", session_key: r.body.session_key,
    session_id: "seeded-session", runtime: "claude-code", cwd, test: true,
  });

  await page.goto(base());
  await page.locator(".rd-row-name", { hasText: "msg-agent" }).click();
  await page.locator(".rd-view-toggle").getByRole("button", { name: "Messages", exact: true }).click();

  // The latest reply's markdown rendered to HTML (heading + bold + list).
  await expect(page.locator(".rd-msg-text:visible strong")).toContainText("demo", {
    timeout: 8_000,
  });
  await expect(page.locator(".rd-msg-text:visible li").first()).toContainText("one");
  // Tool records remain compact rather than becoming extra pin rows.
  await expect(page.locator(".rd-message")).toHaveCount(2);
  // Tools the agent ran collapse into one compact line, not a row each.
  await expect(page.locator(".rd-msg-tools")).toContainText("Bash");
  // The prompt that started the turn shows as context.
  await expect(page.locator(".rd-turn-prompt")).toContainText("tell me about");
  // Reply text is already visible, but it must not hide an active turn.
  await apiPost("/events", { ...(await fixtureHookIdentity(String(r.body.session_key))), runtime: "claude-code", event_type: "PreToolUse", tool_name: "Bash", session_key: r.body.session_key, test: true });
  await expect(page.getByRole("status", { name: "Working", exact: true })).toBeVisible();
  for (const theme of ["dark", "light"]) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole("status", { name: "Working", exact: true }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: `/tmp/messages-progress-${theme}.png` });
    const status = page.getByRole("status", { name: "Working", exact: true });
    expect(await status.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  }
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(page.locator(".rd-turn-progress-block")).toHaveCSS("animation-name", "none");
  await apiPost("/events", { ...(await fixtureHookIdentity(String(r.body.session_key))), runtime: "claude-code", event_type: "PermissionRequest", tool_name: "Bash", session_key: r.body.session_key, test: true });
  await expect(page.getByRole("status", { name: "Needs you", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Open terminal", exact: true }).click();
  await expect(page.locator(".rd-view-toggle").getByRole("button", { name: "Terminal", exact: true })).toHaveAttribute("aria-pressed", "true");
  await page.locator(".rd-view-toggle").getByRole("button", { name: "Messages", exact: true }).click();
  await apiPost("/events", { ...(await fixtureHookIdentity(String(r.body.session_key))), runtime: "claude-code", event_type: "Notification", notification_type: "idle_prompt", session_key: r.body.session_key, test: true });
  await expect(page.locator(".rd-message-turn-status")).toHaveCount(0, { timeout: 12000 });

});

test("annotating a span stores it and sends it back to the agent", async ({
  page,
}) => {
  const cwd = join(homedir(), "rd-msg-e2e");
  mkdirSync(cwd, { recursive: true });
  seedTranscript(cwd);
  const launch = await apiPost("/sessions/launch", {
    // The Claude adapter passes an initial prompt. Ignore that argument while
    // echoing follow-ups, as a real interactive agent would accept both.
    command: "sh -c 'cat'",
    cwd,
    name: "annot-agent",
    runtime: "claude-code",
    in_terminal: false,
    test: true,
  });
  const key = launch.body.session_key as string;
  await apiPost("/events", {
    ...(await fixtureHookIdentity(key)),
    event_type: "SessionStart", session_key: key,
    session_id: "seeded-session", runtime: "claude-code", cwd, test: true,
  });

  await page.goto(base());
  await page.locator(".rd-row-name", { hasText: "annot-agent" }).click();
  await page.locator(".rd-view-toggle").getByRole("button", { name: "Messages", exact: true }).click();
  await expect(page.locator(".rd-msg-text:visible strong")).toBeVisible({
    timeout: 8_000,
  });

  // Select the bold word, which pops the annotation box.
  await page.locator(".rd-msg-text:visible strong").dblclick();
  await expect(page.locator(".rd-annotate-pop")).toBeVisible();
  await page.locator(".rd-annotate-pop textarea").fill("explain this");
  await page.locator(".rd-annotate-actions button").click();

  // Stored server-side.
  await expect
    .poll(async () => {
      const res = await api(`/sessions/${key}/annotations`);
      const d = await res.json();
      return d.annotations?.length ?? 0;
    })
    .toBeGreaterThan(0);

  const saved = await (await api(`/sessions/${key}/annotations`)).json();
  const originalKey = await page.locator(".rd-message").filter({ has: page.locator(".rd-msg-text:visible strong") }).getAttribute("data-message-key");
  expect(saved.annotations[0].message_key).toBe(originalKey);

  // A newly saved note becomes visible immediately without changing tabs.
  await expect(page.locator(".rd-msg-text:visible mark")).toHaveText("demo");
  await page.locator(".rd-msg-text:visible mark").hover();
  await expect(page.getByRole("tooltip")).toHaveText("explain this");

  // Sent to the agent: cat echoes the follow-up into the terminal.
  await page.locator(".rd-view-toggle").getByRole("button", { name: "Terminal", exact: true }).click();
  await expect(
    page.locator(".rd-terminal-slot:visible .xterm-rows"),
  ).toContainText("explain this", { timeout: 5_000 });

  // Later use of the same words must not inherit the earlier comment.
  const slug = cwd.replace(/[^a-zA-Z0-9]/g, "-");
  appendFileSync(join(homedir(), ".claude", "projects", slug, "seeded-session.jsonl"),
    "\n" + [
      { type: "user", message: { role: "user", content: "next question" } },
      { type: "assistant", message: { role: "assistant", content: "A later demo repeats that word." } },
    ].map(record => JSON.stringify(record)).join("\n"));
  await page.reload();
  await page.locator(".rd-view-toggle").getByRole("button", { name: "Messages", exact: true }).click();
  await expect(page.locator(".rd-msg-text:visible")).toContainText("A later demo");
  await expect(page.locator(".rd-msg-text:visible mark")).toHaveCount(0);
  await page.getByRole("button", { name: "Previous turn", exact: true }).click();
  await expect(page.locator(".rd-msg-text:visible mark")).toHaveText("demo");
});
