import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { Messages as ActualMessages } from "./Messages";
import { messageMarkup } from "./AnnotatedText";
import { LEAKY, remoteRefs } from "./test/remoteLoads";

// Messages fetches /sessions/:key/messages directly and polls it.
const transcript = (prompt: string, reply: string) => ({
  messages: [
    { id: 1, role: "user", blocks: [{ type: "text", text: prompt }] },
    { id: 2, role: "assistant", blocks: [{ type: "text", text: reply }] },
  ],
});
const transcripts: Record<string, unknown> = {
  a: transcript("alpha prompt", "ALPHA REPLY"),
  b: transcript("bravo prompt", "BRAVO REPLY"),
  copy: { messages: [{ id: 1, role: "assistant", blocks: [
    { type: "text", text: "**First paragraph**" },
    { type: "tool_result", text: "Internal tool output" },
    { type: "text", text: "Last paragraph" },
  ] }] },
  missing: { messages: [], transcript: { status: "identity_missing", reason: "No conversation ID has been recorded for this session yet." } },
  absent: { messages: [], transcript: { status: "not_found", reason: "The recorded transcript is unavailable." } },
  nativeMissing: { messages: [], transcript: { status: "native_unavailable" } },
  native: { ...transcript("native prompt", "VERIFIED NATIVE REPLY"), transcript: { status: "native_cached", checked_at: 1700000000000 } },
  current: { ...transcript("current prompt", "CURRENT NATIVE REPLY"), transcript: { status: "native_current" } },
  empty: { messages: [], transcript: { status: "ready" } },
};

let scope = 0;
function Messages(props: React.ComponentProps<typeof ActualMessages>) {
  return <ActualMessages {...props} session={props.session ? { ...props.session, key: `${scope}-${props.sessionKey}` } : undefined} sessionKey={`${scope}-${props.sessionKey}`} />;
}
let resolvers: (() => void)[] = [];

beforeEach(() => {
  scope++;
  resolvers = [];
  vi.stubGlobal("fetch", (url: string) => {
    const key = String(url).split("/sessions/")[1]?.split("/")[0]?.replace(/^\d+-/, "") ?? "";
    // Hold each response open so the test can assert what renders BEFORE it lands.
    return new Promise((resolve) => {
      resolvers.push(() =>
        resolve({ json: () => Promise.resolve(transcripts[key] ?? { messages: [] }) } as Response),
      );
    });
  });
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const flush = () => { resolvers.forEach((r) => r()); resolvers = []; };

// Switch sessions WITHOUT a changing React key — the way the dashboard did it
// before the fix. A changed key would unmount the component and hide the bug,
// so these tests deliberately reuse one instance: that is the broken path.
describe("Messages session switching", () => {
  it("never shows the previous session's reply while the next one loads", async () => {
    const { rerender } = render(<Messages sessionKey="a" />);
    flush();
    await waitFor(() => expect(screen.getByText(/ALPHA REPLY/)).toBeTruthy());

    // b's fetch is still in flight. The panel must not still show a's turns.
    rerender(<Messages sessionKey="b" />);
    expect(screen.queryByText(/ALPHA REPLY/)).toBeNull();

    flush();
    await waitFor(() => expect(screen.getByText(/BRAVO REPLY/)).toBeTruthy());
    expect(screen.queryByText(/ALPHA REPLY/)).toBeNull();
  });

  it("shows the original session's reply again when switching back", async () => {
    const { rerender } = render(<Messages sessionKey="a" />);
    flush();
    await waitFor(() => expect(screen.getByText(/ALPHA REPLY/)).toBeTruthy());

    rerender(<Messages sessionKey="b" />);
    flush();
    await waitFor(() => expect(screen.getByText(/BRAVO REPLY/)).toBeTruthy());

    rerender(<Messages sessionKey="a" />);
    expect(screen.queryByText(/BRAVO REPLY/)).toBeNull();
    flush();
    await waitFor(() => expect(screen.getByText(/ALPHA REPLY/)).toBeTruthy());
  });
});


describe("Messages transcript availability", () => {
  it("distinguishes an unidentified conversation from a missing local transcript and an empty one", async () => {
    const { rerender } = render(<Messages sessionKey="missing" />);
    flush();
    await waitFor(() => expect(screen.getByText("Conversation not identified yet")).toBeTruthy());
    expect(screen.getByText("No conversation ID has been recorded for this session yet.")).toBeTruthy();
    expect(screen.queryByText(/No agent reply yet/)).toBeNull();

    rerender(<Messages sessionKey="absent" />);
    expect(screen.queryByText("Conversation not identified yet")).toBeNull();
    flush();
    await waitFor(() => expect(screen.getByText("Conversation transcript not found on this machine")).toBeTruthy());
    expect(screen.getByText("The recorded transcript is unavailable.")).toBeTruthy();
    expect(screen.queryByText(/No agent reply yet/)).toBeNull();

    rerender(<Messages sessionKey="empty" />);
    flush();
    await waitFor(() => expect(screen.getByText("No agent reply yet.")).toBeTruthy());
    expect(screen.queryByText(/not found on this machine/)).toBeNull();
  });

  it("clears the unavailable state when the same session reports its conversation", async () => {
    let response: unknown = { messages: [], transcript: { status: "identity_missing" } };
    vi.stubGlobal("fetch", () => Promise.resolve({ json: () => Promise.resolve(response) }));
    render(<Messages sessionKey="recovering" />);
    await waitFor(() => expect(screen.getByText("Conversation not identified yet")).toBeTruthy());
    response = transcript("recovered prompt", "RECOVERED REPLY");
    await waitFor(() => expect(screen.getByText("RECOVERED REPLY")).toBeTruthy(), { timeout: 4500 });
    expect(screen.queryByText("Conversation not identified yet")).toBeNull();
  });
});


it("copies only the chosen assistant response text, preserving markdown", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  render(<Messages sessionKey="copy" />); flush();
  await waitFor(() => expect(screen.getByText("Last paragraph")).toBeTruthy());
  fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  await waitFor(() => expect(writeText).toHaveBeenCalledWith("**First paragraph**\n\nLast paragraph"));
  expect(writeText).toHaveBeenCalledTimes(1);
});

it("shows cached native history with its notice and removes it on session switch", async () => {
  const view = render(<Messages sessionKey="native" />);
  flush();
  await waitFor(() => expect(screen.getByText(/VERIFIED NATIVE REPLY/)).toBeTruthy());
  expect(screen.getByText(/Showing the last verified conversation/).textContent).toContain("checked at");
  view.rerender(<Messages sessionKey="current" />);
  expect(screen.queryByText(/Showing the last verified conversation/)).toBeNull();
  expect(screen.queryByText(/VERIFIED NATIVE REPLY/)).toBeNull();
  flush();
  await waitFor(() => expect(screen.getByText(/CURRENT NATIVE REPLY/)).toBeTruthy());
  expect(screen.queryByText(/Showing the last verified conversation/)).toBeNull();
});

it("does not claim a cached conversation before the first verified snapshot", async () => {
  render(<Messages sessionKey="nativeMissing" />);
  flush();
  await waitFor(() => expect(screen.getByText("No verified conversation snapshot is available yet.")).toBeTruthy());
  expect(screen.queryByText(/Showing the last verified conversation/)).toBeNull();
});

it("submits the next turn once and retains the draft if delivery fails", async () => {
  const send = vi.spyOn(api,"submitFollowUp").mockRejectedValueOnce(new Error("Could not submit"));
  render(<Messages sessionKey="a" />); flush();
  await screen.findByText("ALPHA REPLY");
  const input = screen.getByPlaceholderText("send a follow-up to the agent…");
  fireEvent.change(input,{target:{value:"Please start the next turn"}});
  fireEvent.click(screen.getByRole("button",{name:"Send"}));
  await waitFor(() => expect(send).toHaveBeenCalledWith(`${scope}-a`,"Please start the next turn"));
  await waitFor(() => expect(screen.getByRole("button",{name:"Send"})).toBeEnabled());
  expect(input).toHaveValue("Please start the next turn");
  send.mockResolvedValueOnce({written:true});
  fireEvent.click(screen.getByRole("button",{name:"Send"}));
  await waitFor(() => expect(input).toHaveValue(""));
  expect(send).toHaveBeenCalledTimes(2); send.mockRestore();
});

it("renders transcript text without anything that loads remotely", () => {
  const root = document.createElement("div");
  root.innerHTML = messageMarkup(LEAKY);
  expect(root.querySelector("strong")?.textContent).toBe("Leak check");
  expect(remoteRefs(root)).toEqual([]);
});


it("keeps progress after reply text and follows working, waiting and idle session states", async () => {
  const session = { key: "a", label: "Alpha", state: "busy", lastEventType: "PreToolUse", lastTool: "Bash", updatedAt: Date.now() } as import("./types").SessionView;
  const open = vi.fn();
  const view = render(<Messages sessionKey="a" session={session} onOpenTerminal={open} />); flush();
  await screen.findByText(/ALPHA REPLY/);
  expect(screen.getByRole("status", { name: "Working" }).textContent).toContain("Bash");
  view.rerender(<Messages sessionKey="a" session={{ ...session, lastEventType: "PostToolUse" }} />);
  expect(screen.getByRole("status", { name: "Working" }).textContent).not.toContain("Bash");
  view.rerender(<Messages sessionKey="a" session={{ ...session, state: "waiting", waitingCause: "approval" }} onOpenTerminal={open} />);
  expect(screen.queryByRole("status", { name: "Working" })).toBeNull();
  expect(screen.getByRole("status", { name: "Needs you" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Open terminal" }));
  expect(open).toHaveBeenCalledOnce();
  view.rerender(<Messages sessionKey="a" session={{ ...session, state: "idle" }} />);
  expect(screen.queryByRole("status", { name: "Working" })).toBeNull();
  expect(screen.queryByRole("status", { name: "Needs you" })).toBeNull();
  expect(screen.getByText(/ALPHA REPLY/)).toBeTruthy();
});

it("shows active progress before any transcript and distinguishes offline and stopped", async () => {
  const session = { key: "empty", label: "Empty", state: "busy", lastEventType: "UserPromptSubmit", updatedAt: Date.now() } as import("./types").SessionView;
  const view = render(<Messages sessionKey="empty" session={session} />); flush();
  await screen.findByText("No agent reply yet.");
  expect(screen.getByRole("status", { name: "Working" })).toBeTruthy();
  view.rerender(<Messages sessionKey="empty" session={session} connected={false} />);
  expect(screen.queryByRole("status", { name: "Working" })).toBeNull();
  expect(screen.getByRole("status", { name: "Connection lost" })).toBeTruthy();
  view.rerender(<Messages sessionKey="empty" session={{ ...session, state: "terminated" }} />);
  expect(screen.getByRole("status", { name: "Stopped" })).toBeTruthy();
});

it("does not imply current work belongs to an older exchange", async () => {
  transcripts.history = { messages: [...transcript("first prompt", "first reply").messages, ...transcript("last prompt", "last reply").messages.map(m => ({ ...m, id: m.id + 2 }))] };
  const session = { key: "history", state: "busy", updatedAt: Date.now() } as import("./types").SessionView;
  render(<Messages sessionKey="history" session={session} />); flush();
  await screen.findByText("last reply");
  expect(screen.getByRole("status", { name: "Working" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Previous turn" }));
  expect(screen.getByText("first reply")).toBeTruthy();
  expect(screen.queryByRole("status", { name: "Working" })).toBeNull();
});
