import { authStatePath, writeOwnedState } from "./run-state";
import { DEVELOPMENT } from "../src/test/editionFeatures";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { waitForOwnedServer } from "./server-readiness";

const __dirname = dirname(fileURLToPath(import.meta.url));

// Boot a real `duckterm serve` for the E2E run, isolated from the dev's state:
//   - DUCKTERM_HOME -> a throwaway temp dir (own db, own token)
//   - DUCKTERM_SUMMARIZER=off -> never shells out to a real agent
//   - DUCKTERM_NO_TERMINAL=1 -> launch never opens a real terminal window,
//     so test runs don't leave orphan terminal tabs behind
// The built dashboard is served by the Python server, which injects the auth
// token into the HTML, so Playwright loading the page is authenticated like a
// real user. Writes the home dir + pid to a state file for teardown/tests.

const PORT = process.env.RD_TEST_PORT || "4399";
const REPO = join(__dirname, "..", "..");

export default async function globalSetup() {
  const runRoot = process.env.RD_TEST_RUN_ROOT;
  if (!runRoot || !process.env.RD_TEST_TMUX_SOCKET || !process.env.RD_TEST_STATE_FILE) {
    throw new Error("Run browser tests with npm run e2e (isolated environment required)");
  }
  // Build the dashboard this run is about to test. Without this, the server
  // serves whatever web/dist happens to hold — we spent an afternoon
  // "testing" a bundle three releases old.
  await new Promise<void>((resolve, reject) => {
    const build = spawn("npm", ["run", "build", "--silent"], {
      cwd: join(__dirname, ".."),
      stdio: "inherit",
    });
    build.on("exit", (code) =>
      code === 0
        ? resolve()
        : reject(new Error(`dashboard build failed (${code})`)),
    );
  });

  const home = mkdtempSync(join(runRoot, "state-"));
  // Development flags are off for everyone by default; the e2e server turns
  // them on except Home, which replaces the starting page, the Fleet
  // monitor, which replaces the Control tower these specs drive, Ask intents,
  // which sends every Ask Oracle message through a classifier the fake LLM
  // can't answer, and review_v2, which replaces the review page these specs drive.
  const developmentFlags = process.env.RD_TEST_DEVELOPMENT_FLAGS;
  writeFileSync(join(home, "flags.json"), JSON.stringify({ enabled: developmentFlags === undefined
    ? DEVELOPMENT.filter(flag => !["home", "fleet_monitor", "ask_intents", "review_v2"].includes(flag))
    : developmentFlags.split(",").filter(Boolean) }));

  // Existing integration workflows deliberately exercise opt-in features.
  // The separate default-off run passes an empty list and tests real defaults.
  const flagNames = (process.env.RD_TEST_FEATURE_FLAGS ?? "cross_computer_collaboration,skill_kits,harness_management,byok,byoc,backup").split(",").filter(Boolean);
  writeFileSync(join(home, "feature-flags.json"), JSON.stringify({ flags: Object.fromEntries(flagNames.map(name => [name, true])) }));

  // Backup UI tests must never collect the developer's actual agent transcripts.
  const testClaudeRoot = join(home, "test-claude");
  const testCodexRoot = join(home, "test-codex");
  mkdirSync(join(testClaudeRoot, "projects"), { recursive: true });
  mkdirSync(join(testCodexRoot, "sessions"), { recursive: true });
  // The MetaHarnesses page installs only for harnesses found on PATH; CI has no
  // Claude Code, so a no-op stub stands in. Nothing launches it
  // (DUCKTERM_NO_TERMINAL), it only has to exist.
  const stubBin = join(home, "bin");
  mkdirSync(stubBin, { recursive: true });
  writeFileSync(join(stubBin, "claude"), "#!/bin/sh\nexit 0\n", { mode: 0o755 });

  // A deterministic stand-in for the LLM backend: the observation-loop spec
  // asserts these exact rules come back as AGENTS.md suggestions. (It also
  // becomes the checkpoint summarizer, which no spec asserts on.)
  const fakeLlm = "python " + "'" + join(__dirname, "fixture-summarizer.py").replaceAll("'", "'\\''") + "'";

  // A private tmux namespace for this run's fixture agents, swept wholesale
  // in global-teardown — never the user's real duckterm socket.
  const tmuxSocket = process.env.RD_TEST_TMUX_SOCKET!;

  const proc = spawn(
    "python",
    [join(REPO, "web", "e2e", "fixture-server.py"), "serve", "--port", PORT],
    {
      cwd: REPO,
      env: {
        ...process.env,
        PATH: `${stubBin}:${process.env.PATH ?? ""}`,
        DUCKTERM_HOME: home,
        DUCKTERM_RELEASE_CHECK: "off",
        CLAUDE_CONFIG_DIR: testClaudeRoot,
        CODEX_HOME: testCodexRoot,
        DUCKTERM_SUMMARIZER_CMD: fakeLlm,
        DUCKTERM_NO_TERMINAL: "1",
        DUCKTERM_NO_BROWSER: "1",
        DUCKTERM_TMUX_SOCKET: tmuxSocket,
        // RD_TEST_EDITION runs the real server as Lite or Code; never inherit the user's.
        DUCKTERM_EDITION: process.env.RD_TEST_EDITION ?? "full",
        PYTHONPATH: join(REPO, "src"),
      },
      stdio: "inherit",
      detached: false,
    },
  );

  // Setup failures do not run global teardown. Reap only our child and home.
  try {
    await waitForOwnedServer(proc, home, `http://127.0.0.1:${PORT}`);
    writeOwnedState({ home, pid: proc.pid!, port: PORT, tmuxSocket });
    // The same cookie /login sets, so pages open signed in like the app's.
    const token = readFileSync(join(home, "token"), "utf8").trim();
    writeFileSync(authStatePath(), JSON.stringify({
      cookies: [{
        name: `duckterm_owner_${PORT}`, value: token, domain: "127.0.0.1", path: "/",
        expires: -1, httpOnly: true, secure: false, sameSite: "Strict",
      }],
      origins: [],
    }), { mode: 0o600 });
  } catch (error) {
    if (proc.pid && proc.exitCode === null && proc.signalCode === null) {
      await new Promise<void>((resolve) => {
        proc.once("exit", () => resolve());
        proc.kill("SIGKILL");
      });
    }
    rmSync(home, { recursive: true, force: true });
    throw error;
  }
}
