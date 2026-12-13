import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { api, apiDelete, apiPost, postEvent, seedSession } from "./helpers";

// MetaHarnesses end to end: add one by path on the MetaHarnesses page, install it
// into a workspace from the dry run, and read what a skill does on the kit's
// page. DuckTerm writes the kit's files itself and never runs a kit's own
// script, so a stray install.sh in the kit is never executed.

test("add a MetaHarness, install it into a workspace and read a skill; the kit's script never runs", async ({
  page,
}, testInfo) => {
  const kit = mkdtempSync(join(tmpdir(), "rd-e2e-kit-"));
  const project = realpathSync(mkdtempSync(join(tmpdir(), "rd-e2e-kit-project-")));
  execFileSync("git", ["init", "-q"], { cwd: project }); // only repositories take kits
  const stamp = Date.now();
  mkdirSync(join(kit, "skills", "ship-it"), { recursive: true });
  writeFileSync(
    join(kit, "skills", "ship-it", "SKILL.md"),
    "---\nname: ship-it\ndescription: Reviews, tests, then ships.\n---\n",
  );
  writeFileSync(
    join(kit, "metaharness.toml"),
    [
      "manifest_version = 1",
      `name = "kit-${stamp}"`,
      'description = "skills and hooks for the e2e test"',
      'version = "0.1.0"',
      "",
      "[[components]]",
      'kind = "skill"',
      'path = "skills/ship-it"',
      "",
    ].join("\n"),
  );
  writeFileSync(join(kit, "install.sh"), "#!/bin/sh\ntouch installed.marker\n", {
    mode: 0o755,
  });
  // A workspace is installable once DuckTerm has launched a session in a
  // repository; a hook-only session's folder doesn't count (security on #591).
  const workspace = `kit-ws-${stamp}`;
  const key = `kit-session-${stamp}`;
  const launched = await apiPost("/sessions/launch", {
    command: "sh -c 'exec cat'",
    cwd: project,
    runtime: "generic",
    session_key: key,
    in_terminal: false,
    test: true,
  });
  expect(launched.status).toBe(200);
  // Its harness's hooks then report in.
  await seedSession(key, { name: "kit agent", group: workspace, cwd: project, test: true });

  try {
    await page.goto("/");
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page.getByRole("button", { name: "MetaHarnesses" }).click();
    await page.getByRole("button", { name: "Add MetaHarness…" }).click();
    await page.getByLabel("MetaHarness folder").fill(kit);
    await page.getByRole("button", { name: "Add", exact: true }).click();

    await expect(page.getByRole("heading", { name: `kit-${stamp}` })).toBeVisible();
    await expect(page.getByText(/Step 2 of 3/)).toBeVisible();
    await page.getByRole("button", { name: "Next: choose workspaces" }).click();
    await page.getByLabel("These workspaces").check();
    await page.getByLabel(workspace, { exact: true }).check();
    await page.getByRole("button", { name: "Review what will change" }).click();

    await expect(page.getByText(/nothing is installed until you press Enable/)).toBeVisible();
    await expect(page.getByText("every harness takes everything")).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("review-1280.png"), fullPage: true });
    expect(existsSync(join(project, ".claude", "skills", "ship-it", "SKILL.md"))).toBe(false);
    await page.getByRole("button", { name: "Enable", exact: true }).click();

    await expect(page.getByRole("heading", { name: `kit-${stamp} is enabled` })).toBeVisible();
    await page.getByRole("button", { name: `Open kit-${stamp}` }).click();
    await expect(page.getByRole("heading", { name: `kit-${stamp}` })).toBeVisible();
    await expect(page.locator(".rd-kits-row", { hasText: workspace })).toContainText("claude-code");
    await page.locator(".rd-kits-group > summary", { hasText: "Skills" }).click();
    await page.locator(".rd-kits-skill > summary", { hasText: "/ship-it" }).click();
    await expect(page.getByText("Reviews, tests, then ships.")).toBeVisible();

    expect(existsSync(join(project, ".claude", "skills", "ship-it", "SKILL.md"))).toBe(true);
    expect(existsSync(join(kit, "installed.marker"))).toBe(false);
    expect(existsSync(join(project, "installed.marker"))).toBe(false);
  } finally {
    await apiPost(`/sessions/${key}/stop`);
    await apiDelete(`/sessions/${key}`);
  }
});

// At phone width the dry-run matrix keeps a readable first column and scrolls
// sideways; before, a 390px viewport wrapped "skill · review-and-ship" one
// letter per line. The screenshots are the owner's preview of the narrow view.
test("the dry-run matrix stays readable at 390px in both themes", async ({ page }, testInfo) => {
  const kit = mkdtempSync(join(tmpdir(), "rd-e2e-kit-"));
  const project = realpathSync(mkdtempSync(join(tmpdir(), "rd-e2e-kit-project-")));
  execFileSync("git", ["init", "-q"], { cwd: project }); // only repositories take kits
  const stamp = Date.now();
  mkdirSync(join(kit, "skills", "review-and-ship"), { recursive: true });
  mkdirSync(join(kit, "teams"));
  writeFileSync(
    join(kit, "skills", "review-and-ship", "SKILL.md"),
    "---\nname: review-and-ship\ndescription: Reviews, tests, then ships.\n---\n",
  );
  writeFileSync(
    join(kit, "teams", "release-squad.toml"),
    [
      'name = "release-squad"',
      'description = "A reviewer beside a builder"',
      "[roles.dev]",
      'card = { purpose = "Builds" }',
      "[roles.reviewer]",
      'card = { purpose = "Reviews" }',
      "",
    ].join("\n"),
  );
  writeFileSync(
    join(kit, "metaharness.toml"),
    [
      "manifest_version = 1",
      `name = "kit-${stamp}"`,
      'description = "a skill and a team, for the narrow matrix"',
      'version = "0.1.0"',
      'teams = ["teams/release-squad.toml"]',
      "",
      "[[components]]",
      'kind = "skill"',
      'path = "skills/review-and-ship"',
      "",
    ].join("\n"),
  );
  const workspace = `kit-ws-${stamp}`;
  await seedSession(`kit-session-${stamp}`, { name: "kit agent", group: workspace, cwd: project });

  await page.setViewportSize({ width: 390, height: 1000 });
  await page.goto("/");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", { name: "MetaHarnesses" }).click();
  await page.getByRole("button", { name: "Add MetaHarness…" }).click();
  await page.getByLabel("MetaHarness folder").fill(kit);
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await page.getByRole("button", { name: "Next: choose workspaces" }).click();
  await page.getByLabel("These workspaces").check();
  await page.getByLabel(workspace, { exact: true }).check();
  await page.getByRole("button", { name: "Review what will change" }).click();
  await expect(page.getByText(/nothing is installed until you press Enable/)).toBeVisible();
  await page.locator(".rd-kits-sec > summary", { hasText: "Skills" }).click();

  const first = page.locator(".rd-kits-plan td").first();
  await expect(first).toContainText("review-and-ship");
  const cell = await first.boundingBox();
  expect(cell?.width ?? 0).toBeGreaterThanOrEqual(150);
  const name = await first.locator(".rd-kits-mono").boundingBox();
  expect(name?.height ?? 0).toBeLessThan(30); // one line, not one letter per line
  const matrix = page.locator(".rd-kits-plan").first();
  const scrolls = await matrix.evaluate((el) => el.scrollWidth > el.clientWidth);
  expect(scrolls).toBe(true);
  const pageWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(pageWidth).toBe(390);
  // the top bar wraps to two rows here; the page starts below it, not over it
  const settings = page.locator(".rd-topbar").getByRole("button", { name: "Settings", exact: true });
  await expect(settings).toBeVisible();
  const hit = await settings.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
  });
  expect(hit).toBe(true);

  await page.screenshot({ path: testInfo.outputPath("review-390-light.png"), fullPage: true });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.screenshot({ path: testInfo.outputPath("review-390-dark.png"), fullPage: true });
  rmSync(kit, { recursive: true, force: true });
});

// A repository deleted between the page's catalog load and Review is left out
// of the review (the next catalog load drops it); the matrix still shows and
// at 390px nothing widens the page.
test("a repository deleted after the catalog load is left out of the review at 390px", async ({ page }) => {
  const kit = mkdtempSync(join(tmpdir(), "rd-e2e-kit-"));
  const project = realpathSync(mkdtempSync(join(tmpdir(), "rd-e2e-kit-project-")));
  execFileSync("git", ["init", "-q"], { cwd: project }); // only repositories take kits
  const stamp = Date.now();
  mkdirSync(join(kit, "skills", "ship-it"), { recursive: true });
  writeFileSync(join(kit, "skills", "ship-it", "SKILL.md"), "---\nname: ship-it\ndescription: Ships.\n---\n");
  writeFileSync(
    join(kit, "metaharness.toml"),
    ["manifest_version = 1", `name = "kit-${stamp}"`, 'description = "for the refusal path"', 'version = "0.1.0"', "", "[[components]]", 'kind = "skill"', 'path = "skills/ship-it"', ""].join("\n"),
  );
  const workspace = `kit-ws-${stamp}`;
  await seedSession(`kit-session-${stamp}`, { name: "kit agent", group: workspace, cwd: project });

  await page.setViewportSize({ width: 390, height: 1000 });
  await page.goto("/");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", { name: "MetaHarnesses" }).click();
  await page.getByRole("button", { name: "Add MetaHarness…" }).click();
  await page.getByLabel("MetaHarness folder").fill(kit);
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await page.getByRole("button", { name: "Next: choose workspaces" }).click();
  await page.getByLabel("These workspaces").check();
  await page.getByLabel(workspace, { exact: true }).check();
  // Deleted after the page listed it: the catalog drops a missing repository
  // on its next load, so this is the window the alert exists for.
  rmSync(project, { recursive: true, force: true });
  await page.getByRole("button", { name: "Review what will change" }).click();

  await expect(page.getByText(/nothing is installed until you press Enable/)).toBeVisible();
  await expect(page.getByText("No repository yet")).toBeVisible();
  await expect(page.locator(".rd-kits-sec > summary", { hasText: "Skills" })).toBeVisible();
  const widths = await page.locator(".rd-kits-page").evaluate((el) => [el.scrollWidth, el.clientWidth]);
  expect(widths[0]).toBeLessThanOrEqual(widths[1]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  rmSync(kit, { recursive: true, force: true });
});

// Browse lives inside the Add form: opening it, moving around and picking a
// manifest must never submit the form. Only the Add button (or Enter in the
// field) registers a kit. The browser is confined to the home folder, so the
// fixture lives under it and is removed afterwards.
test("Browse offers each manifest of a folder and registers nothing until Add is pressed", async ({
  page,
}) => {
  const stamp = Date.now();
  const parent = join(homedir(), ".cache", "duckterm-e2e");
  mkdirSync(parent, { recursive: true });
  const kit = mkdtempSync(join(parent, `kits-${stamp}-`));
  try {
    mkdirSync(join(kit, "skills", "ship-it"), { recursive: true });
    writeFileSync(
      join(kit, "skills", "ship-it", "SKILL.md"),
      "---\nname: ship-it\ndescription: Ships.\n---\n",
    );
    const manifest = (name: string) =>
      [
        "manifest_version = 1",
        `name = "${name}"`,
        'description = "two kits in one folder"',
        'version = "0.1.0"',
        "",
        "[[components]]",
        'kind = "skill"',
        'path = "skills/ship-it"',
        "",
      ].join("\n");
    // the old manifest name and its variants are still offered
    writeFileSync(join(kit, "skill-kit.toml"), manifest(`main-${stamp}`));
    writeFileSync(join(kit, "skill-kit.alt.toml"), manifest(`alt-${stamp}`));
    const registers: string[] = [];
    page.on("request", (r) => {
      if (r.method() === "POST" && r.url().includes("/kits/register")) registers.push(r.postData() ?? "");
    });

    await page.goto("/");
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page.getByRole("button", { name: "MetaHarnesses" }).click();
    await page.getByRole("button", { name: "Add MetaHarness…" }).click();
    await page.getByLabel("MetaHarness folder").fill(kit);
    await page.getByRole("button", { name: "Browse…" }).click();
    await expect(page.getByRole("button", { name: `Use alt-${stamp}` })).toBeVisible();
    await expect(page.getByRole("button", { name: `Use main-${stamp}` })).toBeVisible();
    expect(registers).toEqual([]);
    await page.getByRole("button", { name: `Use alt-${stamp}` }).click();
    await expect(page.getByLabel("MetaHarness folder")).toHaveValue(join(kit, "skill-kit.alt.toml"));
    expect(registers).toEqual([]);
    await page.getByRole("button", { name: "Add", exact: true }).click();
    await expect(page.getByRole("heading", { name: `alt-${stamp}` })).toBeVisible();
    await expect(page.getByText(/Step 2 of 3/)).toBeVisible();
    expect(registers).toHaveLength(1);
    expect(registers[0]).toContain("skill-kit.alt.toml");
  } finally {
    rmSync(kit, { recursive: true, force: true });
  }
});

// The observation loop: corrections seeded for a folder come back as proposed
// AGENTS.md rules (the e2e server's LLM backend is a deterministic script).
test("AGENTS.md suggests rules from observed corrections", async ({ page }) => {
  const dir = mkdtempSync(join(tmpdir(), "rd-e2e-observe-"));
  const key = `e2e-observe-${Date.now()}`;
  await seedSession(key, { name: key, cwd: dir });
  await postEvent({
    event_type: "UserPromptSubmit",
    session_key: key,
    prompt: "build the exporter",
  });
  await postEvent({
    event_type: "UserPromptSubmit",
    session_key: key,
    prompt: "use rg instead of grep please",
  });

  await page.goto("/");
  await page.locator(".rd-row-name", { hasText: key }).click();
  await page.getByRole("button", { name: "AGENTS.md" }).click();
  await page.getByRole("button", { name: /^Suggestions/ }).click();
  await page.getByRole("button", { name: "Review corrections" }).click();

  // Proposals arrive as typed candidates awaiting review.
  const candidate = page.locator(".ar-proposal", {
    hasText: "Use rg, not grep",
  });
  await expect(candidate).toBeVisible({ timeout: 10_000 });

  // Accept one, reject the other; save. Only the accepted rule renders into
  // AGENTS.md; review history stays local and is returned through the API.
  await candidate.getByRole("button", { name: "Accept change" }).click();
  await page
    .locator(".ar-proposal", { hasText: "No emoji" })
    .getByRole("button", { name: "Dismiss" })
    .click();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Rules saved")).toBeVisible();

  expect(readFileSync(join(dir, "AGENTS.md"), "utf8")).toContain(
    "Use rg, not grep",
  );
  const rules = JSON.parse(
    readFileSync(join(dir, ".duckterm-rules.json"), "utf8"),
  ) as { rules: { text: string; status: string }[] };
  expect(rules.rules.map((r) => r.status).sort()).toEqual([
    "active",
  ]);
  const saved = JSON.parse(readFileSync(join(dir, ".duckterm-rules.json"), "utf8"));
  expect(saved).not.toHaveProperty("proposals");
  expect(saved).not.toHaveProperty("capture_fingerprint");
  const review = await (await api(`/agents-md?dir=${encodeURIComponent(dir)}`)).json();
  expect(review.proposals.map((p: { status: string }) => p.status).sort()).toEqual(["accepted", "rejected"]);
  await apiPost(`/sessions/${key}/delete`);
  rmSync(dir, { recursive: true, force: true });
});

// New ▾ › New team: the team templates of every added MetaHarness, and the
// workspace one becomes, through the same request as the card's Create team.
test("New team lists an added MetaHarness's team and creates the workspace with its role cards", async ({
  page,
}, testInfo) => {
  const kit = mkdtempSync(join(tmpdir(), "rd-e2e-team-kit-"));
  const stamp = Date.now();
  mkdirSync(join(kit, "skills", "raise-pr"), { recursive: true });
  mkdirSync(join(kit, "teams"), { recursive: true });
  writeFileSync(
    join(kit, "skills", "raise-pr", "SKILL.md"),
    "---\nname: raise-pr\ndescription: Opens the pull request.\n---\n",
  );
  writeFileSync(
    join(kit, "teams", "squad.toml"),
    [
      'name = "squad"',
      'description = "A builder and a reviewer"',
      "",
      "[roles.builder]",
      'card = { purpose = "Builds what was asked" }',
      'skills = ["raise-pr"]',
      "",
      "[roles.reviewer]",
      'card = { purpose = "Reviews every diff" }',
      "skills = []",
      "",
    ].join("\n"),
  );
  writeFileSync(
    join(kit, "metaharness.toml"),
    [
      "manifest_version = 1",
      `name = "teamkit-${stamp}"`,
      'description = "a team for the e2e test"',
      'version = "0.1.0"',
      'teams = ["teams/squad.toml"]',
      "",
      "[[components]]",
      'kind = "skill"',
      'path = "skills/raise-pr"',
      "",
    ].join("\n"),
  );
  const registered = await apiPost("/kits/register", { kit });
  expect(registered.status).toBe(200);
  const project = realpathSync(mkdtempSync(join(tmpdir(), "rd-e2e-team-project-")));
  execFileSync("git", ["init", "-q"], { cwd: project });

  await page.goto("/");
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.getByRole("button", { name: "New team", exact: true }).click();
  await expect(page.getByRole("heading", { name: "New team" })).toBeVisible();
  await page.getByLabel(`squad from teamkit-${stamp}`).check();
  await expect(page.getByText("builder · reviewer")).toBeVisible();
  const name = `Squad ${stamp}`;
  await page.getByLabel("Workspace name").fill(name);
  await page.getByLabel("Folder the team works in").fill(project);
  // A real harness on this machine would start real agents here; the
  // sessions are the route test's business (test_kit_team_route), not this one's.
  const sessions = page.getByRole("checkbox");
  await expect(sessions).toBeVisible();
  if (await sessions.isEnabled()) await sessions.uncheck();
  await page.screenshot({ path: testInfo.outputPath("new-team-dialog.png") });
  await page.getByRole("button", { name: "Create team", exact: true }).click();

  await expect(page.getByRole("region", { name: "Team roles" })).toContainText("builder");
  await expect(page.getByRole("region", { name: "Team roles" })).toContainText("Reviews every diff");
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("team-workspace.png") });
  // the MetaHarness went into the team's folder at creation, before any session
  expect(existsSync(join(project, ".claude", "skills", "raise-pr", "SKILL.md"))).toBe(true);
});
