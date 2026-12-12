# Floating agent windows

The `floating_agents` development flag enables a Mac-only Float action in the
session toolbar and context menu. Up to eight agents can have separate native
windows. The main terminal and Focus/grid views show a placeholder for an agent
while it floats; the sidebar marks it with a window icon. Show window brings it
forward. Dock or the native close button returns it without stopping its process.

Each window includes the existing duck/state, workspace and computer, terminal,
companion shell panel and a message composer that uses the same submitted-turn
API as Messages. Shell tabs stay on their owning host. Stopped agents retain a
Resume action with the normal conversation-recovery restrictions. An unavailable
host preserves the window and draft; confirmed deletion closes the window.

Window position, size and keep-on-top preference are stored by session identity
in native preferences. Open windows are restored after the dashboard confirms
that their agents still exist. Composer drafts are saved per agent in the same
local browser store. Local and remote IDs remain distinct.

The trusted dashboard uses an explicit native message handler. Every call checks
main-frame identity, the current web view, the expected origin and the native
feature gate. Arbitrary URLs and `window.open` remain external browser actions.
The shell and session HTTP/native allowlists are unchanged by this feature.

Opening a window first replaces all main/grid viewers with placeholders, waits
for WebSocket cleanup, and releases native sockets for that exact host and key.
Docking disposes the child viewers before reattaching in the main window. A
failed handoff keeps the agent in its existing location. The native Edit menu
routes Copy/Paste to the active floating window. Disabling the feature releases
existing windows before the main view can resume ownership.

Verification includes frontend ownership/flag tests, a two-page browser test
using real tmux sessions and WebSockets, narrow/wide captures in both themes,
and native request/transport tests. Browser tests simulate the OS window bridge;
window movement, pinning, relaunch and native closing need Test-app acceptance.
