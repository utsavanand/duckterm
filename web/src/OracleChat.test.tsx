import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, RelayNote, RelayRule } from "./api";
import { OracleChat } from "./OracleChat";
import { LEAKY, remoteRefs } from "./test/remoteLoads";
vi.mock("./api", () => ({
  api: { oracleChat: vi.fn(), fleetAsk: vi.fn(), clearOracleChat: vi.fn(), relayAnswer: vi.fn(), proposeRule: vi.fn(), createRule: vi.fn(), deleteRule: vi.fn() },
}));
const NO_RELAY = { notes: [], rules: [], open: 0 };
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("shows the saved conversation with answers rendered as markdown", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({
    messages: [{ q: "who's stuck?", a: "**architect** is idle\n\n- 4 messages", at: 1 }],
  });
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  const bold = await screen.findByText("architect");
  expect(bold.tagName).toBe("STRONG");
  expect(screen.getByText("4 messages").tagName).toBe("LI");
  expect(screen.queryByText(/\*\*architect\*\*/)).toBeNull();
});

// Record answers carry agent-written titles verbatim (security, #545): a
// title can't load a tracking pixel or hide the page, and the saved chat
// replays it on every load.
it("renders a hostile title in a saved answer without fetching or styling", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({
    messages: [{ q: "where's the spec?", a: "- Spec ![p](https://evil.example/p.png) <style>body{display:none}</style> **by ui-dev**", at: 1 }],
  });
  const { container } = render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  expect((await screen.findByText("by ui-dev")).tagName).toBe("STRONG");
  expect(container.querySelector(".rd-oracle-a img")).toBeNull();
  expect(container.querySelector(".rd-oracle-a style")).toBeNull();
});

it("sends on Enter, not Shift+Enter, and appends the stored exchange", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  let finish!: (v: { answer: string; exchange: { q: string; a: string; at: number }; sessions: string[] }) => void;
  vi.mocked(api.fleetAsk).mockReturnValue(new Promise((r) => { finish = r; }));
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  const box = screen.getByLabelText("Message Oracle");
  fireEvent.change(box, { target: { value: "status?" } });
  fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
  expect(api.fleetAsk).not.toHaveBeenCalled();
  fireEvent.keyDown(box, { key: "Enter" });
  fireEvent.keyDown(box, { key: "Enter" });
  expect(api.fleetAsk).toHaveBeenCalledTimes(1);
  expect(api.fleetAsk).toHaveBeenCalledWith("status?", undefined, expect.stringMatching(/^[a-f0-9]{32}$/), expect.any(AbortSignal), expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(box).toHaveValue("");
  expect(screen.getByRole("status")).toHaveTextContent("Starting");
  await act(async () => {
    finish({ answer: "all _quiet_", exchange: { q: "status?", a: "all _quiet_", at: 2 }, sessions: [] });
  });
  expect(screen.getByText("quiet").tagName).toBe("EM");
  expect(screen.queryByRole("status")).toBeNull();
});

it("keeps a failed question in the box so it can be resent", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.fleetAsk).mockRejectedValue(new Error("no summarizer backend"));
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  const box = screen.getByLabelText("Message Oracle");
  fireEvent.change(box, { target: { value: "status?" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("no summarizer backend");
  expect(box).toHaveValue("status?");
});

it("offers example questions on an empty chat and sends one when clicked", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.fleetAsk).mockReturnValue(new Promise(() => {}));
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  const example = await screen.findByRole("button", { name: "Which sessions are waiting on me?" });
  fireEvent.click(example);
  expect(api.fleetAsk).toHaveBeenCalledWith("Which sessions are waiting on me?", undefined, expect.stringMatching(/^[a-f0-9]{32}$/), expect.any(AbortSignal), expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(screen.queryByRole("button", { name: "Which sessions are waiting on me?" })).toBeNull();
});

it("hides the example questions once a conversation exists", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [{ q: "hi", a: "hello", at: 1 }] });
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  await screen.findByText("hello");
  expect(screen.queryByRole("button", { name: /waiting on me/ })).toBeNull();
});

const question: RelayNote = { id: "n1", session_key: "pm", name: "product-manager", folder: "Entourage", runtime: "claude-code", kind: "question", urgency: "blocked", status: "open", created_at: 1, question: "Want me to spec that fix?", excerpt: "It makes a differentiator work. Want me to spec that fix?" };

it("shows an open question note and relays a typed reply", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.relayAnswer).mockResolvedValue({ note: { ...question, status: "answered" } });
  const onRelayChange = vi.fn();
  render(<OracleChat relay={{ notes: [question], rules: [], open: 1 }} onRelayChange={onRelayChange} />);
  expect(screen.getByText("1 needs you")).toBeVisible();
  expect(screen.getByText("Want me to spec that fix?")).toBeVisible();
  fireEvent.change(screen.getByLabelText("Reply to product-manager"), { target: { value: "Yes, spec it" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Reply" })); });
  expect(api.relayAnswer).toHaveBeenCalledWith("n1", "Yes, spec it");
  expect(onRelayChange).toHaveBeenCalled();
});

it("says how a closed note was delivered", () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  const inbox: RelayNote = { ...question, status: "answered", answer: "Yes", answered_by: "owner", route: "inbox", route_reason: "Its prompt isn't empty, so there may be a draft. Send it to the inbox instead." };
  render(<OracleChat relay={{ notes: [inbox], rules: [], open: 0 }} onRelayChange={() => {}} />);
  expect(screen.getByText(/You replied "Yes"\. It couldn't be typed right now \(its prompt isn't empty, so there may be a draft\), so it's in its inbox/)).toBeVisible();
  expect(screen.queryByLabelText("Reply to product-manager")).toBeNull();
});

it("pre-fills a reply drafted by an answer rule and shows how close it is to acting alone", () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  const drafted: RelayNote = { ...question, suggestion: { rule_id: "R2", reply: "Yes, continue." } };
  const rules: RelayRule[] = [{ id: "R2", kind: "answer", keywords: ["keep going"], reply: "Yes, continue.", mode: "draft", streak: 3 }];
  render(<OracleChat relay={{ notes: [drafted], rules, open: 1 }} onRelayChange={() => {}} />);
  expect(screen.getByLabelText("Reply to product-manager")).toHaveValue("Yes, continue.");
  expect(screen.getByText(/Drafted by R2\. Send it unchanged 7 more times/)).toBeVisible();
});

it("answers approvals with buttons, and sends menu questions to the agent's terminal", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.relayAnswer).mockResolvedValue({ note: question });
  const onOpenTerminal = vi.fn();
  const approval: RelayNote = { ...question, id: "a1", kind: "approval", question: undefined, tool: "Bash", detail: "pytest -q" };
  const choice: RelayNote = {
    ...question, id: "c1", kind: "choice", session_key: "rel", name: "release-dev", question: undefined,
    questions: [{ question: "Merge PR #66?", options: ["Yes", "Hold"] }, { question: "Which rule applies?", options: ["release-dev releases"] }],
  };
  render(<OracleChat relay={{ notes: [approval, choice], rules: [], open: 2 }} onRelayChange={() => {}} onOpenTerminal={onOpenTerminal} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve" })); });
  expect(api.relayAnswer).toHaveBeenCalledWith("a1", "approve");
  expect(screen.getByText("Merge PR #66?")).toBeVisible();
  expect(screen.getByText("Which rule applies?")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Yes" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Open release-dev's terminal" }));
  expect(onOpenTerminal).toHaveBeenCalledWith("rel");
  expect(api.relayAnswer).toHaveBeenCalledTimes(1);
});

it("turns an always sentence into a proposed rule, creates it on confirm, and stops it by id", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  const rule: RelayRule = { kind: "approval", summary: "Approve pytest in Duckterm.", tool: "Bash", command_pattern: "^pytest\\b", folder: "Duckterm", action: "approve" };
  vi.mocked(api.proposeRule).mockResolvedValue({ rule });
  vi.mocked(api.createRule).mockResolvedValue({ rule: { ...rule, id: "R1" } });
  vi.mocked(api.deleteRule).mockResolvedValue(undefined);
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} />);
  const box = screen.getByLabelText("Message Oracle");
  fireEvent.change(box, { target: { value: "Always approve pytest in Duckterm" } });
  await act(async () => { fireEvent.keyDown(box, { key: "Enter" }); });
  expect(api.proposeRule).toHaveBeenCalledWith("Always approve pytest in Duckterm", expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(api.fleetAsk).not.toHaveBeenCalled();
  expect(screen.getByText("Duckterm workspace")).toBeVisible();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Create rule" })); });
  expect(api.createRule).toHaveBeenCalledWith(rule);
  expect(screen.getByText(/Created R1: Approve pytest in Duckterm\./)).toBeVisible();
  fireEvent.change(box, { target: { value: "stop r1" } });
  await act(async () => { fireEvent.keyDown(box, { key: "Enter" }); });
  expect(api.deleteRule).toHaveBeenCalledWith("R1");
  expect(screen.getByText("Stopped R1.")).toBeVisible();
});

it("labels offers apart from needs-you notes and turns listed options into one-click replies", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.relayAnswer).mockResolvedValue({ note: question });
  const offer: RelayNote = { ...question, id: "o1", urgency: "offer", question: "Want the quiz deck too?", options: ["Yes, make it", "Not now"] };
  render(<OracleChat relay={{ notes: [question, offer], rules: [], open: 1 }} onRelayChange={() => {}} />);
  expect(screen.getByRole("group", { name: "Needs you from product-manager" })).toBeVisible();
  expect(screen.getByRole("group", { name: "Offer from product-manager" })).toBeVisible();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Yes, make it" })); });
  expect(api.relayAnswer).toHaveBeenCalledWith("o1", "Yes, make it");
});

it("a slow reply refresh cannot erase a newer answer", async () => {
  vi.useFakeTimers();
  try {
    const queued = { q: "Ask QA", a: "Sent", at: 1, key: "q-one", to: "main-qa" };
    vi.mocked(api.oracleChat).mockResolvedValueOnce({ messages: [queued] });
    let refreshed!: (value: { messages: typeof queued[] }) => void;
    vi.mocked(api.oracleChat).mockReturnValueOnce(new Promise(resolve => { refreshed = resolve; }));
    vi.mocked(api.fleetAsk).mockResolvedValue({ answer: "New answer", exchange: { q: "Status?", a: "New answer", at: 2 }, sessions: [] });
    render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
    await act(async () => {});
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(api.oracleChat).toHaveBeenCalledTimes(2);
    fireEvent.change(screen.getByLabelText("Message Oracle"), { target: { value: "Status?" } });
    await act(async () => { fireEvent.keyDown(screen.getByLabelText("Message Oracle"), { key: "Enter" }); });
    expect(screen.getByText("New answer")).toBeVisible();
    await act(async () => { refreshed({ messages: [queued] }); });
    expect(screen.getByText("New answer")).toBeVisible();
  } finally { cleanup(); vi.useRealTimers(); }
});


it("renders agent inbox replies literally, including image markup and markdown", async () => {
  const answer = '<img src="https://example.invalid/reply-probe">\n**literal text**';
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [{
    q: "Ask QA", a: "Sent", at: 1, key: "q-reply", to: "main-qa",
    reply: { status: "answered", answer, answered_at: 2 },
  }] });
  const { container } = render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} />);
  const reply = await screen.findByText(answer, { normalizer: text => text });
  expect(reply.textContent).toBe(answer);
  expect(reply).toHaveStyle({ whiteSpace: "pre-wrap", overflowWrap: "anywhere" });
  expect(container.querySelector("img")).toBeNull();
  expect(reply.querySelector("strong")).toBeNull();
});

it("renders Oracle answers without anything that loads remotely", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [{ q: "status?", a: LEAKY, at: 1 }] });
  const { container } = render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} onClose={() => {}} />);
  expect((await screen.findByText("Leak check")).tagName).toBe("STRONG");
  expect(remoteRefs(container)).toEqual([]);
});

it("with standing_orders, a keep-it-moving sentence proposes an order and the strip shows what Oracle did under it", async () => {
  const { edition, FULL } = await import("./test/editions");
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  const words = "Could you keep DuckTerm development moving until 0.4.241 ships?";
  vi.mocked(api.proposeRule).mockResolvedValue({ rule: { kind: "order", summary: "Keep DuckTerm moving", text: words, folder: "Duckterm", hours: 72 } });
  vi.mocked(api.deleteRule).mockResolvedValue(undefined);
  const now = Date.now();
  const order: RelayRule = {
    id: "R3", kind: "order", summary: "Keep DuckTerm moving", text: words, folder: "Duckterm", expires_at: now + 49 * 3_600_000,
    activity: [
      { session_key: "m", name: "main-dev", at: now - 5 * 60_000, escalated: true },
      { session_key: "r", name: "release-dev", at: now - 12 * 60_000, escalated: false },
      { session_key: "r", name: "release-dev", at: now - 2 * 3_600_000, escalated: false },
    ],
  };
  const expired: RelayRule = { ...order, id: "R2", text: "an old order", expires_at: now - 1, activity: [] };
  const onChange = vi.fn();
  render(<OracleChat relay={{ ...NO_RELAY, rules: [expired, order] }} onRelayChange={onChange} />, { wrapper: edition([...FULL, "standing_orders"]) });
  const strip = screen.getByRole("region", { name: "Standing order R3" });
  expect(strip).toHaveTextContent(words);
  expect(strip).toHaveTextContent("Duckterm · ends in 2 days");
  expect(strip).toHaveTextContent("Moved along: release-dev 12 min ago (2×).");
  expect(strip).toHaveTextContent("Asked you about main-dev: it kept stopping.");
  expect(screen.queryByText("an old order")).toBeNull();

  const box = screen.getByLabelText("Message Oracle");
  fireEvent.change(box, { target: { value: words } });
  await act(async () => { fireEvent.keyDown(box, { key: "Enter" }); });
  expect(api.fleetAsk).not.toHaveBeenCalled();
  expect(screen.getByRole("group", { name: "Proposed rule" })).toHaveTextContent("Proposed standing order");
  expect(screen.getByRole("button", { name: "Start order" })).toBeVisible();

  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Stop" })); });
  expect(api.deleteRule).toHaveBeenCalledWith("R3");
  expect(onChange).toHaveBeenCalled();
});

it("without standing_orders, the same sentence is a question and no strip shows", async () => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.fleetAsk).mockResolvedValue({ answer: "y", exchange: { q: "x", a: "y", at: 1 }, sessions: [] });
  const order: RelayRule = { id: "R3", kind: "order", text: "keep it moving", expires_at: Date.now() + 3_600_000, activity: [] };
  render(<OracleChat relay={{ ...NO_RELAY, rules: [order] }} onRelayChange={() => {}} />);
  expect(screen.queryByRole("region", { name: "Standing order R3" })).toBeNull();
  const box = screen.getByLabelText("Message Oracle");
  fireEvent.change(box, { target: { value: "Keep DuckTerm moving until it ships" } });
  await act(async () => { fireEvent.keyDown(box, { key: "Enter" }); });
  expect(api.proposeRule).not.toHaveBeenCalled();
});
