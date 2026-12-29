# Feature flags

Every feature ships on (owner, 2026-12-22). Work that is still being built can
ship inside the app but stay off for everyone: it goes in `DEVELOPMENT` in
`src/duckterm/editions.py`, and an instance turns it on by listing it in
`flags.json` in its DuckTerm home (`~/.duckterm/flags.json` unless
`DUCKTERM_HOME` says otherwise) and restarting:

```json
{"enabled": ["<flag>"]}
```

The server adds enabled flags to the edition's feature list, so `GET /edition`
and the inbox's `features` show them, the dashboard renders the gated surfaces,
and the gated routes answer. Without the flag those routes return 403;
dashboard routes also carry `code: feature_unavailable`. A name that is no longer under development is
ignored, so a left-over file never blocks startup once a feature ships; a
malformed file stops startup, like a bad `edition.json`.

A flag is a local opt-in, not a licence boundary and not a security boundary.
Any process that can write the DuckTerm home, or the target of a symlink there,
can turn a flag on. Flags keep unfinished work out of other people's way; they
do not keep anyone out.

## Release switches

All seven switches are on in distributed Lite, Code and Full builds (since
0.4.247; `byoc` only in Full). An installation can turn one off locally in
`feature-flags.json` in the instance home:

```json
{"flags": {"send_report": false}}
```

| Flag | Controls hidden and operations blocked when set false |
|------|-------------------------------------------------------|
| `cross_computer_collaboration` | Cross-computer collaboration setup and exchange. Local inbox remains available. |
| `skill_kits` | Settings → MetaHarnesses (add, review, install, verify, Create team, uninstall), a session's Flows tab, the `/kits/*`, `/api/v1/session/kits/*` and legacy `/harnesses` routes, and `duckterm kit` validate/plan/install/verify/uninstall/run/runs. |
| `harness_management` | Harness installation and setup. Existing local harnesses remain usable. |
| `byok` | API-key configuration and use, including deleting a saved key. Existing keys are retained; turn the switch back on to remove one through DuckTerm. |
| `byoc` | Cloud/remote workspace management, including native Mac Settings controls. Available only in Full. |
| `send_report` | Send/retry controls in the Mac and browser bug reporters and `POST /bugreport/file`. ZIP download and email drafts remain available. |
| `backup` | Backup controls and operations. Existing backups are retained. Cloud destinations also require BYOC. |

Restart DuckTerm after changes. Settings → Feature flags shows effective
availability. A missing file, or a switch the file leaves out, means on; only an
explicit `false` turns a switch off. A file DuckTerm cannot read (bad JSON, an
unknown switch, a value that is not true or false) turns all seven off, since it
may hold a `false`, and Settings → Feature flags says the configuration is
invalid. Configuration belongs to the installation and must not be bundled in
releases. No configuration is rewritten when DuckTerm reads it.

## In development

| Flag | What it gates | Since | Ships when |
|------|---------------|-------|------------|
| `delegation` | Delegation: the owner hands Oracle the project management of one workspace from the Fleet monitor's Delegation tab (workspace required, a goal, 72 hours unless changed, 14 days at most) and takes it away with one click. Every 30 minutes one deep model call at high effort reads each agent in that workspace (state, checkpoint, recent terminal output, open questions to the owner) and lists what is held up and by whom. Oracle types a message only to an agent that is the holdup, saying what waits on it: at most 3 per review, one per agent per hour, never to a busy agent or one outside the workspace. Two messages to an agent in four hours that didn't move its work, and anything only the owner can decide, go to the tab's Needs you list. Oracle also answers what agents in the workspace ask the owner, as it is asked, for the kinds of decision the owner gave: everyday choices, disputes between agents and read-only commands (on unless unticked); tests and checks, which run the agent's own code, and pushes of the agent's own branch with new pull requests (each off unless ticked). A read-only or test command is approved only if it is one of the shapes listed in `core/delegation_commands.py`, the agent's own hook is holding the request (a terminal prompt is never answered), and it runs in a checkout DuckTerm launched whose own git config holds nothing beyond what `git init`, `clone` and `gh` write. A push is never approved as the agent's command. When Oracle decides for one, DuckTerm pushes the commit the agent's branch is at, to that same branch (never origin's default, which origin itself is asked for) on the https or ssh origin recorded for that repository when the delegation was given (never another repository's), from a repository DuckTerm makes for it that reads none of the agent's, the owner's or the system's git config and runs no hooks; the agent's command is refused with a note saying what was pushed. A pull request is opened the same way, by `gh pr create` with `--repo`, `--head`, `--title` and `--body` from an empty folder (`--fill` stays with the owner). A repository with hooks of its own, a second remote or a local-folder origin is left to the owner. Questions about pushing, branches, merging, releasing, deleting data, security and spending always stay with the owner, as does any question that spells out a command, path or address or has letters from another alphabet, and pick-one menus; at most 10 decisions an hour and 5 per agent. Each answer is typed as Oracle's with its reason and listed under Decided for you, which stays readable after the delegation ends. Standing orders keep working beside it; an agent in a delegated workspace gets no standing-order nudge. | 2026-12-19 | Security review passes, and the owner has run a delegation on their fleet and its messages moved work without reaching agents that weren't a holdup. Standing orders are removed when it ships. Owner's call. |

## Graduated

When a flag ships, its row moves here with the release that removed it.

| Flag | What it was | Shipped in |
|------|-------------|------------|
| `idle_stopping` | The per-session 30-minute idle-stop checkbox, automatic worker, Pulse records and idle-stop API. Still requires per-session opt-in. Sessions with observed ScheduleWakeup, CronCreate or /loop use remain running because timer completion cannot be verified, including after cancellation or Resume. History older than retention or exceeding bounded verification limits also keeps the session running. | 0.4.247, on in every edition |
| `background_rule_suggestions` | Reconcile original observations after checkpoints in Code/Full. Pending proposals and capture fingerprints stay in DuckTerm home under `rule-reviews/`, keyed by canonical directory path. The manual Suggest button is independent. | 0.4.247, on in every edition |
| `autopilot` | The Autopilot sidebar row and page, putting a flow on autopilot, and the `/api/autopilot` routes. Runs flows in Docker sandboxes on this Mac with the owner's Claude subscription; the GitHub issues trigger is polled every 2 minutes. | 0.4.247, on in every edition |
| `ducky_remote` | Ducky accounts: `duckterm ducky signin`/`signout`/`account` (GitHub device flow, or `--apple` for Sign in with Apple in the browser; then this Mac registers its address and certificate pin with the account service), and the bridge's `POST /v1/pair/account`, where a phone on the same account presents a 5-minute ticket and waits as pending until the owner allows it on the Mac, comparing a 4-digit code. While the listener runs and this Mac is signed in, it also keeps an outbound connection to the account relay, so a signed-in phone reaches it away from the LAN; the phone's TLS still ends on this Mac. When an agent asks for permission, waits on the owner or finishes its turn, this Mac asks the service to push to the account phones it has allowed (one push per agent that needs the owner per 30 s, and one for any agents finishing within 30 s). The push title is the kind of moment and the agent ("Approve · ui-dev", "Question · main-qa-2", "2 agents finished"), with one short sentence under it (at most 90 characters; a command is summarised, never pasted). Approvals arrive Time Sensitive, questions normally with up to three answer buttons, and finished turns quietly, batched into one push per 30 s. In Ducky's Settings each kind (gating: approvals and questions the agent is stopped on; actionable: other questions; informational: finished turns) is On, Quiet or Off for that iPhone; the phone sends its choice with its push key, this Mac skips a kind that's Off and sends a Quiet one without sound, and gating can't be Off. All of this is sealed under a key each phone gives this Mac over the pinned bridge (`POST /v2/push-key`); the service and Apple see only "An agent needs you" or "An agent finished its turn", and Ducky's notification extension opens the rest. Tapping opens that agent, and Reply sends a typed answer through the phone message route (no Approve on the phone). Ducky on the iPhone signs in with Apple or GitHub, and Settings › Delete account deletes the account, its devices and push tokens, and revokes the Apple grant. The account service itself (`python -m duckterm.cloud`) is not deployed yet. | 0.4.247, on in every edition |
| `paid_plans` | The Mac reads its Ducky account's paid plan from the account service (`GET /v1/me`) at startup and every 15 minutes, and keeps it in `ducky-plan.json`. A copy older than 24 hours counts as free. `GET /account/plan` returns it with the paid features that apply to this edition (Fjord Teams Paid covers Fjord Teams; Fjord Works Paid covers both). `POST /account/plan/refresh` reads it again now. Nothing is gated on it yet: the relay, push and cloud machines enforce a plan on the service side, and the app only uses it to choose screens. Needs a signed-in Ducky account (`ducky_remote`). | 0.4.247, on in every edition |
| `standing_orders` | Standing orders for Oracle: the owner tells Ask Oracle to keep a workspace moving ("keep DuckTerm development moving until 0.4.241 ships"). One fast model call reads the workspace and how long it lasts (72 hours unless the owner says); the owner's own words are kept and the order is created only on the owner's click. Once a minute, an idle agent in that workspace with no mail, no open question to the owner and nothing typed, 10 minutes after its turn ended, gets the owner's words pasted with "carry on with your next step" (at most once an hour). After 3 nudges in a row answered without a tool call, Oracle stops and asks the owner in a Needs you note. Oracle chat shows the order and what it did under it; "stop R<n>" ends it. Oracle never answers an agent's question for the owner. | 0.4.247, on in Full |
| `home` | The Home page: the first page the dashboard opens on, a 12-column grid of movable widgets sized to fill the window (Teams and Autopilot one row each, Spend, and Pulse on the left, where Pulse is the Fleet monitor's feed of merges, releases and artifacts from `GET /home/pulse`; pull requests grouped as Needs attention and Open and rated Safe/Medium/High from the review buckets, where Safe ones merge through the Touch ID approval, over Needs you rows answered in place in the middle; the Ask DuckTerm chat down the right, where, with `oracle_messages` on, `@session question` goes to that session's inbox and its answer comes back in the chat), and `GET`/`PUT /layouts/home`. Create (new views, widgets, shortcuts) is shown disabled. Layout is saved in `home-layout.json`. The Control Tower stays until Home replaces it. | 0.4.246, on in every edition |
| `multiple_shells` | Companion shell tabs: create up to eight shells per agent, switch, rename, and close individual shells. Shells keep running when collapsed. Existing single-shell controls remain available while off. | 0.4.246, on in every edition |
| `floating_agents` | Mac agent windows: Float, Dock, keep-on-top, saved geometry and companion shells. Browsers keep the main workspace. | 0.4.246, on in every edition |
| `browser_pane` | Mac-only full-window browser: Back to session, session tabs, navigation, separate persistent sign-ins on macOS 14+ (ephemeral on macOS 13), pop-out and Clear browsing data. No dashboard scripts or credentials in browser pages. Flag off keeps external browsing. | 0.4.246, on in every edition |
| `ask_intents` | Ask Oracle and Home chat read each message with one fast model call that returns its intent and the agents, workspaces, PRs, topics and times it mentions, checked against a roster of running agents and those finished in the last day (name, workspace, state, published purpose and activity, open tasks). An agent id outside the roster, or any other answer outside the contract, runs nothing. Built so far: "what is X doing" reads only that agent (its newest checkpoint summary with state and age, the prompts and replies since it, and its terminal only mid-turn); "who's stuck" reads the roster and the open questions to the owner; a message to one agent is a plan to confirm (with `oracle_messages`). List questions come back as records with no answer call: what needs the owner, artifacts by title in every workspace (removed ones included), tasks in progress (recent and stale apart), token use per agent (cache reads apart, UTC days), a health checklist (checkpoints, open questions, recent interruptions), and messages the owner sent agents with the prompts agents received in their terminals (typed, or delivered by DuckTerm). History questions search memory items, summary chunks, tasks, agent messages, recent prompts and replies, pre–Oct 12 digests, commit messages, and merges and releases in the local clones; one fast call keeps the on-topic records and one call answers with "recorded on" dates. A question about the whole fleet over a period summarises each workspace first when its summaries are too long for one call. Pull request questions read a copy of the PR list for every agent, kept for 5 minutes and rebuilt in the background when older (the first question waits for it; the health checklist never does): "which PRs need me" lists conflicts, failing CI, ready and open ones with the copy's time, and a question about one PR reads its row plus every record that mentions it. With `oracle_messages`, writes are cards in Ask Oracle that run only on the owner's click: answer an agent's open question (the roster shows each agent's newest one), checkpoint, stop and restart (one agent at 0.9 confidence or more; the card shows what it is doing now, and restart keeps its harness and model), and approve, which only opens the Approve screen (Touch ID merges). A question sent to an agent first shows what the records already say, with "Ask anyway". Other questions are answered as before. Workspace chats are unchanged. | 0.4.246, on in every edition |
| `oracle_messages` | Ask Oracle sends a message to one agent: an @ recipient picker that delivers the owner's words verbatim, and plain-language requests ("tell release-dev to …") read by one fast model call. Verbatim text to one agent sends at once; reworded text or an unclear recipient asks the owner to confirm. Delivery is the owner inbox message, the same as the duck card. | 0.4.246, on in every edition |
| `review_v2` | The rebuilt pull request review page in the Mono lab style: Map, Changes, Files, Release readiness and History tabs; a folder tree beside the diff; asking about or leaving a note on any line; chat folded until opened; and one-click fix requests from Release readiness to the authoring session's inbox or the PR on GitHub. Without it the current Diff, Review and History page stays. | 0.4.246, on in every edition |
| `fleet_monitor` | The Fleet monitor layout replacing the Control tower: tabs for Ask Oracle (default), Agent fleet and Analytics, a Needs you banner, a Needs you window with every card that needs the owner, the Pulse rail (`GET /fleet/pulse`), and Agent fleet pods by subfolder with what each agent is doing and arrows when one agent writes to another (`GET /fleet/mail`: sender, recipient and time from the last 10 minutes, never the text). | 0.4.246, on in Full |
| `support` | The Support sidebar row under Oracle and its chat, and `POST /support/ask`, `GET`/`DELETE /support/chat`. Each question is one model call over the bundled user guide (`src/duckterm/support/guide.md`, public in the wheel) plus this instance's version, edition, features and `duckterm doctor` results. The conversation is kept in `support-chat.json`. Full edition only, because the row lives in the Oracle sidebar. | 0.4.246, on in Full |

## Adding a flag

1. Add the name to `DEVELOPMENT` in `src/duckterm/editions.py` and route its
   paths to it in `_path_feature`.
2. Gate the dashboard surface with `useFeature("<flag>")`; add the name to the
   `Feature` type in `web/src/edition.tsx` and to `DEVELOPMENT` in
   `web/src/test/editionFeatures.ts`.
3. Add a row above. `tests/unit/test_feature_flags.py` fails until it exists.
