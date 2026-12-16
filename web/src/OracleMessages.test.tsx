import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, OracleRouted } from "./api";
import { OracleChat } from "./OracleChat";
import { edition, FULL } from "./test/editions";
vi.mock("./api", () => ({
  api: { oracleChat: vi.fn(), fleetAsk: vi.fn(), clearOracleChat: vi.fn(), messageSession: vi.fn() },
}));
const NO_RELAY = { notes: [], rules: [], open: 0 };
const AGENTS = [
  { id: "rel", name: "release-dev", folder: "Duckterm/leadership" },
  { id: "md1", name: "main-dev", folder: "Duckterm/core" },
  { id: "md2", name: "main-dev-2", folder: "Duckterm/core" },
];
beforeEach(() => {
  vi.mocked(api.oracleChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.messageSession).mockImplementation(async (key, text, _mode, _rk, question) =>
    ({ delivered: "inbox", exchange: { q: question ?? "", a: `Sent to ${AGENTS.find(a => a.id === key)?.name}: ${text}`, at: Date.now() } }));
});
afterEach(() => { cleanup(); vi.resetAllMocks(); });

function chat(features = [...FULL, "oracle_messages"]) {
  render(<OracleChat relay={NO_RELAY} onRelayChange={() => {}} agents={AGENTS} />, { wrapper: edition(features) });
  return screen.getByLabelText("Message Oracle");
}
// fleetAsk's overloads make vi.mocked pick the folder signature.
const routed = (r: OracleRouted) => vi.mocked(api.fleetAsk).mockResolvedValue(r as never);
function type(box: HTMLElement, text: string) {
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}

it("sends the owner's words unchanged to the agent picked with @, with no model call", async () => {
  const box = chat();
  fireEvent.click(screen.getByRole("button", { name: "Message one agent" }));
  fireEvent.change(screen.getByLabelText("Find an agent"), { target: { value: "release" } });
  fireEvent.click(screen.getByRole("option", { name: /release-dev/ }));
  type(box, "Hold #470 until QA passes");
  expect(within(screen.getByRole("group", { name: "Message to release-dev" })).queryByText(MARK)).toBeNull();
  // Saved to the chat history as the owner's @ line and Oracle's confirmation.
  await screen.findByText("Sent to release-dev: Hold #470 until QA passes");
  expect(screen.getByText("@release-dev Hold #470 until QA passes")).toBeVisible();
  expect(screen.queryByRole("group", { name: "Message to release-dev" })).toBeNull();
  expect(api.messageSession).toHaveBeenCalledWith("rel", "Hold #470 until QA passes", "inbox", expect.any(String), "@release-dev Hold #470 until QA passes");
  expect(api.fleetAsk).not.toHaveBeenCalled();
});

it.each(["rules", "stop R1"])("sends %j to the agent picked with @ instead of running it as a command", async (text) => {
  const box = chat();
  fireEvent.click(screen.getByRole("button", { name: "Message one agent" }));
  fireEvent.click(screen.getByRole("option", { name: /release-dev/ }));
  type(box, text);
  await screen.findByText(`Sent to release-dev: ${text}`);
  expect(api.messageSession).toHaveBeenCalledWith("rel", text, "inbox", expect.any(String), `@release-dev ${text}`);
});

it("waits for Send before delivering text the model reworded", async () => {
  routed({ plan: { ...AGENTS[0], text: "Please hold PR #470." } });
  type(chat(), "get release-dev to hold 470");
  const card = await screen.findByRole("group", { name: "Message to release-dev" });
  expect(card).toHaveTextContent("Please hold PR #470.");
  expect(api.messageSession).not.toHaveBeenCalled();
  fireEvent.click(within(card).getByRole("button", { name: "Send" }));
  await screen.findByText("Sent to release-dev: Please hold PR #470.");
  expect(api.messageSession).toHaveBeenCalledWith("rel", "Please hold PR #470.", "inbox", expect.any(String), "get release-dev to hold 470");
});

const MARK = "Oracle's wording, not yours. Check it before sending.";

// Agents' self-descriptions reach the model that writes the text (security review of #544).
it.each([
  ["get release-dev to hold 470", "Please hold PR #470.", true],
  // Any shorter piece can drop a negation or a condition, or start mid-word (security review of #658).
  ["tell release-dev not to merge 470 yet", "merge 470", true],
  ["tell release-dev don't merge 470", "merge 470", true],
  ["tell release-dev to wait for QA then merge 470", "merge 470", true],
  ["tell release-dev to unmerge 470", "merge 470", true],
  ["tell release-dev to hold 470", "HOLD 470", true],
  ["tell release-dev to hold 470", "   ", true],
  ["Tell release-dev to hold #470", "hold #470", false],
  ["tell release-dev: hold #470", "hold  #470", false],
  ["hold #470", "hold #470", false],
])("keeps %j above the Send card and marks text that isn't the owner's (%j)", async (said, text, marked) => {
  routed({ plan: { ...AGENTS[0], text } });
  type(chat(), said);
  const card = await screen.findByRole("group", { name: "Message to release-dev" });
  expect(screen.getByText(said, { selector: ".rd-oracle-q" })).toBeVisible();
  if (marked) expect(within(card).getByText(MARK)).toBeVisible();
  else expect(within(card).queryByText(MARK)).toBeNull();
});

it.each([
  ["tell main-dev to rebase on main", "rebase on main", false],
  // A fragment of the owner's words can flip the meaning (security review of #474).
  ["tell main-dev not to merge yet", "merge", true],
])("asks which agent when unsure, then shows the text for Send after a pick (%j)", async (said, text, marked) => {
  routed({ clarify: { text, candidates: AGENTS.slice(1) } });
  type(chat(), said);
  const ask = await screen.findByRole("group", { name: "Which agent did you mean?" });
  expect(ask).toHaveTextContent("Nothing was sent");
  fireEvent.click(within(ask).getByRole("button", { name: /main-dev-2/ }));
  expect(within(ask).queryByRole("button")).toBeNull();
  const card = await screen.findByRole("group", { name: "Message to main-dev-2" });
  expect(card).toHaveTextContent(text);
  expect(within(card).queryByText(MARK) !== null).toBe(marked);
  expect(api.messageSession).not.toHaveBeenCalled();
  fireEvent.click(within(card).getByRole("button", { name: "Send" }));
  await waitFor(() => expect(api.messageSession).toHaveBeenCalledWith("md2", text, "inbox", expect.any(String), said));
});

it("Cancel leaves a reworded message unsent", async () => {
  routed({ plan: { ...AGENTS[0], text: "Please hold PR #470." } });
  type(chat(), "get release-dev to hold 470");
  const card = await screen.findByRole("group", { name: "Message to release-dev" });
  fireEvent.click(within(card).getByRole("button", { name: "Cancel" }));
  expect(card).toHaveTextContent("Not sent to release-dev");
  expect(api.messageSession).not.toHaveBeenCalled();
});

it("without the flag there is no @ and questions go out without a request key", async () => {
  vi.mocked(api.fleetAsk).mockResolvedValue({ answer: "ok", exchange: { q: "tell x", a: "ok", at: 1 }, sessions: [] });
  type(chat([...FULL]), "tell release-dev to hold");
  await waitFor(() => expect(api.fleetAsk).toHaveBeenCalledWith("tell release-dev to hold", undefined, undefined, expect.any(AbortSignal), expect.stringMatching(/^[a-f0-9]{32}$/)));
  expect(screen.queryByRole("button", { name: "Message one agent" })).toBeNull();
});
