<div align="center">

<img src="web/src/assets/duckmark.svg" width="72" alt="Fjord Works logo" />

# Fjord Teams and Fjord Works

DuckTeams is now Fjord Teams; DuckWorks is now Fjord Works. Existing installations
update in place. The `fjord` command and the existing `duckterm` command run the same CLI.

**One workspace for your coding agents: live terminals, nested sessions, shared connectors, and project files.**

[![CI](https://github.com/utsavanand/duckterm/actions/workflows/ci.yml/badge.svg)](https://github.com/utsavanand/duckterm/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/utsavanand/duckterm)](https://github.com/utsavanand/duckterm/releases)
[![License: FSL-1.1-MIT](https://img.shields.io/badge/license-FSL--1.1--MIT-blue)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)](pyproject.toml)

[Install](#install) · [First session](#your-first-session) · [Features](#features) · [Mac app](#mac-app) · [How it works](#how-it-works) · [Development](#development)

<img src="docs/screenshot.png" alt="Fjord dashboard with nested coding agents, a live terminal, the Edit file action, and the connectors panel" width="100%" />

</div>

## What is this?

Claude Code, Codex, and Copilot live in terminal tabs. Running several at once
means alt-tabbing to find the one that's waiting on you, losing track of which
branch each is on, and having no way to ask "what has that session actually
done?"

Both apps launch each agent into a tmux-backed PTY it owns and renders it in
the Mac app with xterm.js — a real terminal you type into, not a transcript
viewer. Around the terminals it shows what a terminal can't:

- which session **needs you right now** (hook-driven state: busy / waiting / idle)
- **context pressure** per session — tokens used, model, and a "checkpoint or
  compact" warning before the window fills
- **approvals as buttons** — permission prompts resolve from the dashboard
- in Fjord Works, an **Ask Oracle** button — ask questions about all running sessions at once
  ("who's stuck?", "what has refactor-auth done so far?")

Sessions survive server restarts (tmux), run in isolated git worktrees when you
want parallel attempts, and fork — including conversation forks for Claude Code.

## Install

**Two separate apps are available for Apple Silicon Macs running macOS 13+:**

- [Fjord Teams](https://github.com/utsavanand/duckterm/releases/latest/download/Fjord-Teams-macos-arm64.dmg): coding-agent sessions, workspaces, files, PR review, folder chat and saved memory.
- [Fjord Works](https://github.com/utsavanand/duckterm/releases/latest/download/Fjord-Works-macos-arm64.dmg): those features plus Oracle and remote workspaces.

Open the installer, drag the app to **Applications**, then open it from there.
Each app includes Python, tmux, the dashboard and its local backend. They can
run side by side with separate workspaces. Install and sign in to your coding
agent separately; Git is needed for Git workstreams.

Existing Lite and Code installations become Fjord Teams when updated; Full
becomes Fjord Works. Use **Settings → Update & restart** in the existing app to
keep its workspace and update profile. Its filename may retain the old name.
There is no in-app edition switch and no automatic data move between apps.

For other platforms or CLI setup, see [installation documentation](docs/installation.md#browser-and-cli-installation).

## Your first session

1. In the dashboard, choose **New → New session**.
2. Choose an installed agent and the project directory you want it to work in.
3. Launch the session and type your task into its terminal.
4. Use folders to organize agents, **Messages** to read their conversations,
   and **Shell** for project commands.

For agent event reporting, install hooks for the agent you use **before launching
new sessions**. Run the applicable command in another terminal:

```sh
# Claude Code
duckterm install-hooks --agent claude-code --global
# Codex
duckterm install-hooks --agent codex --global
```

These commands update that agent's user-level configuration. Hook capabilities
vary by runtime; Codex approval prompts must still be answered in its terminal.
Run `duckterm doctor` to check dependencies, hooks, and server connectivity.
For an app-only installation, use
`"/Applications/Fjord Teams.app/Contents/Resources/bin/duckterm"` in place of
`duckterm` in these commands. The app also makes that CLI available inside new
Fjord agent terminals. It does not replace a CLI installed with pipx. Updated
apps may retain their original filename; use that installed path.
See [installation, upgrades, and troubleshooting](docs/installation.md) for help.

## Features

**Terminals, first-class**
- Every session is a live xterm.js terminal: type, paste, Ctrl-C, 5000 lines of
  scrollback. Six color themes, assignable globally, per folder, or per session.
- Launch with any of your installed oh-my-zsh prompt themes per session,
  without touching your `.zshrc`.

**Fleet control**
- Folders nest and drag; each folder opens as a **grid** — iTerm-style splits
  (drag a pane onto another's edge to restack), resize bars, a dock for
  collapsed sessions, a folder switcher.
- Stop is a pause (Resume relaunches — continuing the conversation for Claude
  Code); Archive is final; Delete requires a second click.
- Ask Oracle: one question, answered from a digest of every running session's
  state, goal, and screen.

**The structured layer**
- **Messages view** — the conversation rendered as HTML; select any span of a
  reply, attach a note, and it's sent back to the agent as a follow-up turn.
  Pin individual messages to revisit them from the strip above the terminal.
  Hover a pin icon for a short excerpt; click it to open the message. These
  pins survive restarts and retain a saved copy if the transcript changes.
- **Sub-agent tree** — Task-tool sub-agents nested under their parent, live.
- **Worktrees & forks** — launch into an isolated worktree per attempt; fork a
  session's git state or (Claude Code) its conversation; compare branches.
- **AGENTS.md that learns** — "Suggest from corrections" distills the feedback
  you've given agents (annotations, follow-up prompts) into proposed rules you
  review before saving.
- **Installable MetaHarnesses** — register a collection of skills/hooks/sub-agents
  (e.g. uv-suite) and install it into any project from the dashboard, with
  per-MetaHarness option pickers and compatibility declarations.
  Contract: [docs/harnesses.md](docs/harnesses.md).

## Ducky for iPhone

Ducky shows this Mac's sessions in collapsible folders, with search and filters
for active sessions and agents needing you. Finished and interrupted sessions
remain visible; archived and merged sessions are hidden. Remote computers and
other Fjord edition workspaces are separate.

In the Mac app, choose **Pair iPhone…**, scan the invitation and approve the
phone with Mac authentication. Enable **Allow conversations with agents** to
read Claude Code/Codex replies and send short messages. Existing pairings retain
status-only access; create a new invitation to grant conversations. Permission
prompts must still be answered on the Mac.

Messages queue until the agent has an empty prompt and nobody has typed in its
terminal for two minutes. A queue receipt confirms storage on the Mac;
**Delivered** confirms terminal delivery, not that the agent has read it. The
queue expires after 15 minutes. An uncertain delivery is never automatically
replayed. Restarting the backend cancels unsent queued messages.

The phone shows the latest 100 plain user/assistant messages, bounded to 256 KiB,
from supported local transcripts. It refreshes while open. Keep Fjord open
and use a network that permits phone-to-Mac connections; networks with client
isolation can block pairing and refresh even when both devices have Wi-Fi.

## Session inboxes

Agents can send persistent assignments to other sessions in their shared folder.
Supported runtimes receive a task-end reminder for accepted, unanswered work.
See [inbox delivery and safeguards](docs/inbox-delivery.md).

## Backups

`duckterm backup` archives the database, checkpoints, and Claude/Codex transcripts.
It is off by default: turn on the `backup` feature flag first
([feature flags](docs/feature-flags.md)). Until then, quit Fjord and copy
`~/.duckterm` instead. Use `--to PATH` for another local destination or
`--to gs://BUCKET/prefix` for upload with your existing gcloud login (cloud
upload also needs the `byoc` flag). See [backup and restore](docs/backups.md).

## Shared connectors

Connectors can run on one shared host for local and remote agents. Provider
credentials stay on that host; each agent machine enrolls once with a workspace
certificate. See [shared connector setup and enrollment](docs/shared-connectors.md).

## Mac app

For a **new installation** on an Apple Silicon Mac running macOS 13+, download
[Fjord Teams](https://github.com/utsavanand/duckterm/releases/latest/download/Fjord-Teams-macos-arm64.dmg)
or [Fjord Works](https://github.com/utsavanand/duckterm/releases/latest/download/Fjord-Works-macos-arm64.dmg).
Open the installer and drag the app to Applications, then open it there. Its
Python, backend, tmux and hook tools are packaged together and updated with it.
Your installed Python and project virtual environments are unchanged.

**Existing users: use Settings → Update & restart in your installed app.**
Existing Lite users must not reinstall from the website: that fresh Fjord Teams
build opens a separate, empty workspace. The updater preserves the existing
workspace, profile and update feed. The two apps remain separate installations.

The app opens the dashboard in a native window with a Dock icon and notifications.
Signed and notarized release apps open without a security override.
For Intel Mac, Linux, or Windows setup, see the [installation documentation](docs/installation.md#browser-and-cli-installation).
See [native build instructions](mac/README.md) for development.

## How it works

One Python asyncio server (no framework), SQLite for history, tmux for session
persistence. Agents report through their own hook systems (`duckterm
install-hooks`) — session start, tool use, permission requests — which drive
the state badges, approvals, and the sub-agent tree. The terminal is a binary
WebSocket carrying raw PTY bytes to xterm.js; context-pressure numbers are read
from the agent's transcript on disk. Everything runs on 127.0.0.1: GETs are
loopback-gated, state-changing POSTs are token-gated.

Fjord is the terminal-forward sibling of
[Rubberduck](https://github.com/utsavanand/rubber-duck), which *watches* agents
you run in your own terminal tabs instead of owning the PTY. Install either or
both.

## Development

```sh
git clone https://github.com/utsavanand/duckterm.git
cd duckterm
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
(cd web && npm ci && npm run build)
DUCKTERM_INSTANCE=dev duckterm serve
```

To run the release gate, install the browser test runtime first:

```sh
(cd web && npx playwright install chromium)
scripts/gate.sh
```

## License

[FSL-1.1-MIT](LICENSE) — the Functional Source License. You can read, run,
modify, and redistribute Fjord for any purpose except offering a
competing product; each release automatically becomes plain MIT two years
after it ships.
