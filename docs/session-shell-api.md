# Session shell backend

The owner's shell is a separate `rd_<session-key>-sh` tmux session on the owning
host. It opens only on request, using the session worktree (or cwd) and the
owner's configured login shell. Additional shells are detached tmux windows in
that same session, with a maximum of eight. No database identity or schema migration is added.

All owner routes below require the owner credential, including GET. Session API bearer
credentials are rejected on these routes. Browser cross-origin protection applies as usual.

| Route | Behavior |
| --- | --- |
| GET `/sessions/:key/shell` | Read status without spawning |
| POST `/sessions/:key/shell` | Open or return the existing shell; `{}` is idempotent; `{"create":true}` opens another shell |
| DELETE `/sessions/:key/shell` | Close, or request confirmation for a foreground job |
| GET `/sessions/:key/shell/terminal` | WebSocket attached to the first already-open shell |
| GET `/sessions/:key/shell/:id` | Status of one existing shell |
| PATCH `/sessions/:key/shell/:id` | Rename with `{"name":"Server"}` (1–32 printable characters) |
| DELETE `/sessions/:key/shell/:id` | Close only that shell, using the same foreground confirmation |
| GET `/sessions/:key/shell/:id/terminal` | WebSocket attached to the verified shell pane |

Additional-shell creation and all `:id` routes require the default-off
`multiple_shells` feature on the owning host. No commands or host/cwd/environment
overrides are accepted. Status includes a `multiple` capability boolean so a new
client retains the single-shell controls when connected to an older remote host.
Collection status includes `shells`, each with a stable numeric tmux window `id`,
`name`, `cwd`, and the foreground fields below. Create also returns `selected_id`.
The legacy routes without an ID select the first surviving shell. A close never
closes another window; archive/delete removes the entire owned shell session.
Window IDs are checked against both the session name and its owner tag; tmux can
otherwise resolve an ID belonging to another session.

Names and shell processes survive application/server restarts in tmux. Selection,
panel height and collapsed state are per-agent browser preferences. Switching or
collapsing destroys only the viewer; background commands and drafts remain.
Double-click or F2 renames a tab. Within the shell panel, Control+Tab switches,
Control+Shift+Tab switches back and Control+Shift+backtick creates a shell.
These shortcuts do not intercept input in the agent terminal.

An open status includes `open`, `pane_id`, `foreground`, `confirmation_required`
and `confirmation_token`. A closed status has `open:false`, `foreground:null`
and `confirmation_required:false`. An unconfirmed busy close returns HTTP 409
with the current status and `closed:false`. After owner confirmation, retry with
`{"force":true,"confirmation_token":"<returned token>"}`. A token for a changed
pane, foreground process group or command requires confirmation again. This is
an observation check, not an atomic process freeze: a job may change immediately
after inspection. Unknown foreground state also requires confirmation. Background
jobs are not separately enumerated. Successful close returns `closed:true`.

The WebSocket uses binary input/output and text `{"resize":{"cols":93,"rows":27}}`
frames, like the agent terminal. Native clients send `X-Duckterm-Token`. Browser
clients offer `duckterm-shell` and `duckterm-owner.<owner-token>` as subprotocols;
the server selects `duckterm-shell`. Never put credentials in the URL. Input frames
are limited to 64 KiB, dimensions to 500 columns and 300 rows.

Collapse or disconnect closes only the viewer. Agent Stop/Restart leaves the shell
alive. Committed archive and delete destroy it, including after server restart.
Archive Undo leaves it alone. Reopening after a server restart finds it by derived
name and verifies its owner-shell tag; an unrelated terminal at that name is not
adopted as a shell or killed by shell cleanup. It also does not block archive or
delete of the parent agent. An in-flight spawn settles before archive/delete can proceed.

The shell has no agent supervisor, capture pipe, lifecycle events or session
credentials. A helper clears inherited DuckTerm/agent identity variables *inside*
tmux, after global environment inheritance, then sets `DUCKTERM_INTERNAL=1` so
installed hooks remain inert. This is identity separation, not an OS sandbox:
commands run as the owner, who can intentionally access their own files. DuckTerm
does not record shell output in v1; tmux scrollback and the owner's ordinary shell
history still exist. Shells are excluded from agent reconciliation by their explicit ownership tag, not by a name suffix. Older agent keys ending in `-sh` remain discoverable and can still be archived or deleted, although they cannot open a sibling shell. Agent tmux
reads, writes, kills and liveness checks use exact targets to prevent prefix
matching a surviving sibling shell after the agent exits.

Only recorded DuckTerm-owned terminals qualify; watched/heartbeat sessions and
archived/merged/pending-archive sessions return 409. Missing host-local sessions
return 404; unavailable tmux returns 503. A missing project folder returns 409.
The request cannot override the host, cwd, environment or command. Remote clients
must route these endpoints to the selected session's owning host. The native/UI
transport integration is separate work: it must report an unreachable remote as
unavailable and must never retry on the local host.

## Agent read-only snapshots

With the default-off `multiple_shells` flag enabled, an enrolled agent can read
its own already-open companion shells:

```
duckterm session shells
duckterm session shell read
duckterm session shell read "Dev server" --lines 200
```

`session shells` returns IDs, names, directories and foreground commands.
`session shell read [SHELL]` prints a plain-text snapshot, selecting the first
open shell by default, or an exact ID/name. Renaming refuses a name already used
by another shell in the same session. Existing duplicates created outside DuckTerm
require an ID.
The default is 200 lines; the accepted range is 1–2000. A closed or missing shell
returns a useful error and CLI exit code 1. No shell is opened automatically.

GET `/api/v1/session/shells` and GET `/api/v1/session/shell/read?lines=200&shell=ID`
authenticate the agent's own bearer credential and derive its session key on the
server. They accept no host, session, cwd, command or environment overrides.
The server checks the owning session and tmux ownership tag before capturing the
verified pane. Revoked credentials, foreign IDs, ambiguous names and unavailable
hosts fail closed. Existing owner controls and WebSocket routes remain owner-only.

Capture is one-shot and strips terminal escape/control sequences and Unicode
format characters, including invisible direction overrides. There is no
agent input, creation, close, rename or streaming endpoint. Output is not copied
into DuckTerm's history or automatically added to prompts. Shell output is
untrusted data and may contain secrets typed by the owner; enabling this feature
grants that agent access to those contents. The agent-side command runs on the
session's own computer, without remote-to-local fallback.
