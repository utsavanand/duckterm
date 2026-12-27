import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "./api";
import { FolderView } from "./FolderView";
import { LEAKY, remoteRefs } from "./test/remoteLoads";
import { edition, CODE, CORE_ONLY, FULL, LITE } from "./test/editions";
import { StaticEdition } from "./edition";
vi.mock("./api", () => ({ api: { folderChat: vi.fn(), fleetAsk: vi.fn(), folderArtifacts: vi.fn(), folderRecipients: vi.fn(), folderDispatch: vi.fn() } }));
vi.mock("./FolderDetails", () => ({ FolderDetails: ({ presentation }: { presentation?: string }) => <aside>{presentation === "overview" ? "Workspace overview" : "Workspace details"}</aside> }));
vi.mock("./ArtifactsView", () => ({ ArtifactsView: ({ folder }: { folder: string }) => <p>Files from {folder}</p> }));
beforeEach(() => { vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))); });
afterEach(() => { cleanup(); vi.resetAllMocks(); });
it("opens a reduced capability profile on Overview without mounting or requesting folder chat", async () => {
  render(<FolderView folder="Website" />, { wrapper: edition(CORE_ONLY, "lite") });
  await act(async () => {});
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tabpanel", { name: "Overview" })).toHaveTextContent("Workspace overview");
  expect(screen.queryByRole("tab", { name: "Chat" })).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /Details/ })).toBeNull();
  fireEvent.keyDown(screen.getByRole("tab", { name: "Overview" }), { key: "ArrowRight" });
  expect(screen.getByRole("tab", { name: "Artifacts" })).toHaveFocus();
  expect(screen.getByText("Files from Website")).toBeVisible();
  expect(api.folderChat).not.toHaveBeenCalled();
  expect(api.fleetAsk).not.toHaveBeenCalled();
  expect(api.folderRecipients).not.toHaveBeenCalled();
});
it.each([["lite", LITE], ["code", CODE], ["full", FULL]])("%s keeps Chat as default and preserves a draft through Overview", async (_id, features) => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  render(<FolderView folder="Website" />, { wrapper: edition(features as string[]) });
  await act(async () => {});
  const input = screen.getByRole("textbox");
  fireEvent.change(input, { target: { value: "Keep this draft" } });
  expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true");
  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  expect(screen.getByRole("tabpanel", { name: "Overview" })).toBeVisible();
  expect(screen.getAllByRole("complementary")).toHaveLength(1);
  fireEvent.click(screen.getByRole("tab", { name: "Chat" }));
  expect(screen.getByRole("textbox")).toBe(input);
  expect(input).toHaveValue("Keep this draft");
  expect(api.folderChat).toHaveBeenCalledExactlyOnceWith("Website");
});
it("hides a mounted chat and chooses an available tab after edition capabilities change", async () => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  const view = render(<StaticEdition features={FULL}><FolderView folder="Website" /></StaticEdition>);
  await act(async () => {});
  view.rerender(<StaticEdition features={CORE_ONLY} id="lite"><FolderView folder="Website" /></StaticEdition>);
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByLabelText("Ask this workspace")).toBeNull();
  expect(api.folderChat).toHaveBeenCalledTimes(1);
});
it("sends only the selected folder and keeps the answer when switching tabs", async () => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.fleetAsk).mockResolvedValue({ answer: "Ready", exchange: { q: "Status?", a: "Ready", at: 1 }, sessions: [] });
  render(<FolderView folder="Website/Research" />, { wrapper: edition(FULL) });
  await act(async () => {});
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Status?" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
  expect(api.fleetAsk).toHaveBeenCalledExactlyOnceWith("Status?", "Website/Research", expect.any(String), undefined, expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(screen.getByText("Ready")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Sessions" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "Artifacts" }));
  expect(screen.getByText("Files from Website/Research")).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "Chat" }));
  expect(screen.getByText("Ready")).toBeVisible();
});
it("ignores in-flight answers after changing folders", async () => {
  let finish!: (value: Awaited<ReturnType<typeof api.fleetAsk>>) => void;
  vi.mocked(api.folderChat).mockImplementation(folder => Promise.resolve({ messages: [{ q: folder, a: folder + " history", at: 1 }] }));
  vi.mocked(api.fleetAsk).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const view = render(<FolderView folder="a" />, { wrapper: edition(FULL) });
  await screen.findByText("a history");
  fireEvent.click(screen.getByRole("button", { name: "What needs my attention?" }));
  view.rerender(<FolderView folder="b" />);
  await screen.findByText("b history");
  await act(async () => { finish({ answer: "Old answer", exchange: { q: "old", a: "Old answer", at: 2 }, sessions: [] }); });
  expect(screen.queryByText("Old answer")).not.toBeInTheDocument();
  expect(screen.getByText("b history")).toBeVisible();
});
it("preserves a failed question and lets history failures retry", async () => {
  vi.mocked(api.folderChat).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ messages: [] });
  vi.mocked(api.fleetAsk).mockRejectedValue(new Error("summarizer unavailable"));
  render(<FolderView folder="a" />, { wrapper: edition(FULL) });
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await act(async () => {});
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep my question" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("summarizer unavailable");
  expect(screen.getByRole("textbox")).toHaveValue("Keep my question");
});

const recipients = { identity: "folder-id", sessions: [
  { session_id: "ui-1", name: "ui-dev", state: "busy", eligible: true, reason: null },
  { session_id: "qa-1", name: "qa", state: "idle", eligible: false, reason: "No inbox" },
], folders: [{ path: "Website/Research", name: "Research", recipients: [{ session_id: "research-1", name: "research", state: "busy", eligible: true, reason: null }] }] };
async function openPicker() {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.folderRecipients).mockResolvedValue(recipients);
  render(<FolderView folder="Website" />, { wrapper: edition(FULL) });
  await act(async () => {});
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "@" } });
  await screen.findByRole("option", { name: /ui-dev/ });
}
it("selects a scoped recipient with the keyboard and sends an owner request", async () => {
  await openPicker();
  expect(screen.getByRole("option", { name: /qa/ })).toBeDisabled();
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowDown" });
  expect(screen.getByRole("option", { name: /ui-dev/ })).toHaveFocus();
  fireEvent.click(screen.getByRole("option", { name: /ui-dev/ }));
  expect(screen.getByText("@ui-dev · Session")).toBeVisible();
  vi.mocked(api.folderDispatch).mockResolvedValue({ exchange: { q: "Review this", a: "", at: 2, dispatch: { request_key: "test", target: { kind: "session", id: "ui-1" }, label: "ui-dev", recipients: [{ session_id: "ui-1", name: "ui-dev", message_id: "q-test", status: "queued", answer: null }] } } });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Review this" } });
  fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" }));
  await screen.findByText("ui-dev · Queued in inbox");
  expect(api.folderDispatch).toHaveBeenCalledWith("Website", expect.objectContaining({ identity: "folder-id", text: "Review this", target: { kind: "session", id: "ui-1" }, recipients: ["ui-1"] }), expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(api.fleetAsk).not.toHaveBeenCalled();
});
it("reviews subfolder recipients before sending and preserves cancelled drafts", async () => {
  await openPicker();
  fireEvent.click(screen.getByRole("option", { name: /Research/ }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Check sources" } });
  fireEvent.click(screen.getByRole("button", { name: "Review recipients" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("research · busy");
  expect(api.folderDispatch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("textbox")).toHaveValue("Check sources");
  expect(api.folderDispatch).not.toHaveBeenCalled();
});
it("reuses the submission key after a network failure and keeps the message", async () => {
  await openPicker();
  fireEvent.click(screen.getByRole("option", { name: /ui-dev/ }));
  vi.mocked(api.folderDispatch).mockRejectedValue(new Error("offline"));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Keep this task" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" })); });
  expect(screen.getByRole("textbox")).toHaveValue("Keep this task");
  const first = vi.mocked(api.folderDispatch).mock.calls[0][1];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" })); });
  expect(vi.mocked(api.folderDispatch).mock.calls[1][1]).toEqual(first);
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
});
it("removing a mention restores natural-language routing", async () => {
  await openPicker();
  fireEvent.click(screen.getByRole("option", { name: /ui-dev/ }));
  fireEvent.click(screen.getByRole("button", { name: "Remove recipient" }));
  vi.mocked(api.fleetAsk).mockResolvedValue({ answer: "Ready", exchange: { q: "Status", a: "Ready", at: 1 }, sessions: [] });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Status" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
  expect(api.fleetAsk).toHaveBeenCalledWith("Status", "Website", expect.any(String), undefined, expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(api.folderDispatch).not.toHaveBeenCalled();
});

it("sends a natural-language message only after the owner confirms its plan", async () => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  vi.mocked(api.fleetAsk).mockRejectedValueOnce(new Error("connection lost"));
  render(<FolderView folder="Website" />, { wrapper: edition(FULL) });
  await act(async () => {});
  const message = "Ask ui-dev to report progress";
  fireEvent.change(screen.getByRole("textbox"), { target: { value: message } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
  const first = vi.mocked(api.fleetAsk).mock.calls[0];
  expect(screen.getByRole("textbox")).toHaveValue(message);
  const plan = { identity: "id-1", target: { kind: "session" as const, id: "ui-1" }, label: "ui-dev", text: "Please report your progress.", recipients: [{ session_id: "ui-1", name: "ui-dev" }] };
  vi.mocked(api.fleetAsk).mockResolvedValue({ plan });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
  expect(vi.mocked(api.fleetAsk).mock.calls[1].slice(0, 3)).toEqual(first.slice(0, 3));
  expect(vi.mocked(api.fleetAsk).mock.calls[1][4]).not.toEqual(first[4]);
  const dialog = screen.getByRole("dialog", { name: "Confirm message" });
  expect(dialog).toHaveTextContent("Nothing has been sent yet");
  expect(dialog).toHaveTextContent("Please report your progress.");
  expect(api.folderDispatch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog", { name: "Confirm message" })).toBeNull();
  expect(screen.getByRole("textbox")).toHaveValue(message);
  expect(api.folderDispatch).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
  vi.mocked(api.folderDispatch).mockRejectedValueOnce(new Error("Recipients changed"));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Recipients changed");
  vi.mocked(api.folderDispatch).mockResolvedValue({ exchange: { q: plan.text, a: "", at: 2, dispatch: { request_key: "k", target: plan.target, label: "ui-dev", recipients: [{ session_id: "ui-1", name: "ui-dev", message_id: "q-test", status: "queued", answer: null }] } } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" })); });
  const [sent, retried] = vi.mocked(api.folderDispatch).mock.calls;
  expect(sent).toEqual(["Website", { identity: "id-1", target: plan.target, text: plan.text, request_key: expect.any(String), recipients: ["ui-1"] }, expect.stringMatching(/^[a-f0-9]{32}$/)]);
  expect(retried[1].request_key).toBe(sent[1].request_key);
  expect(screen.queryByRole("dialog", { name: "Confirm message" })).toBeNull();
  expect(screen.getByText("ui-dev · Queued in inbox")).toBeVisible();
});

it("asking again after a lost send reuses the plan's key, and a later send gets a new one", async () => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  const plan = { identity: "id-1", target: { kind: "session" as const, id: "ui-1" }, label: "ui-dev", text: "Please report your progress.", recipients: [{ session_id: "ui-1", name: "ui-dev" }] };
  vi.mocked(api.fleetAsk).mockResolvedValue({ plan });
  render(<FolderView folder="Website" />, { wrapper: edition(FULL) });
  await act(async () => {});
  const askAndSend = async () => {
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Ask ui-dev to report progress" } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" })); });
  };
  vi.mocked(api.folderDispatch).mockRejectedValueOnce(new Error("connection lost"));
  await askAndSend();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  vi.mocked(api.folderDispatch).mockResolvedValue({ exchange: { q: plan.text, a: "", at: 2, dispatch: { request_key: "k", target: plan.target, label: "ui-dev", recipients: [{ session_id: "ui-1", name: "ui-dev", message_id: "q-test", status: "queued", answer: null }] } } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Ask" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Send to ui-dev" })); });
  await askAndSend();
  const [lost, resent, repeat] = vi.mocked(api.folderDispatch).mock.calls.map(call => call[1].request_key);
  expect(resent).toBe(lost);
  expect(repeat).not.toBe(lost);
});

it("keeps suggestion buttons read-only even when a recipient is selected", async () => {
  await openPicker();
  fireEvent.click(screen.getByRole("option", { name: /ui-dev/ }));
  vi.mocked(api.fleetAsk).mockResolvedValue({ answer: "Ready", exchange: { q: "Status", a: "Ready", at: 1 }, sessions: [] });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "What needs my attention?" })); });
  expect(api.fleetAsk).toHaveBeenCalledWith("What needs my attention?", "Website", undefined, undefined, expect.stringMatching(/^[a-f0-9]{32}$/));
  expect(api.folderDispatch).not.toHaveBeenCalled();
});
it("renders workspace answers and agent replies without anything that loads remotely", async () => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [
    { q: "Status?", a: LEAKY, at: 1 },
    { q: "Review this", a: "", at: 2, dispatch: { request_key: "k", target: { kind: "session", id: "ui-1" }, label: "ui-dev",
      recipients: [{ session_id: "ui-1", name: "ui-dev", message_id: "q-test", status: "answered", answer: LEAKY }] } },
  ] });
  const { container } = render(<FolderView folder="Website" />, { wrapper: edition(FULL) });
  expect(await screen.findAllByText("Leak check")).toHaveLength(2);
  expect(remoteRefs(container)).toEqual([]);
});

it("requires the Full edition and autopilot capability for Flows", async () => {
  vi.mocked(api.folderChat).mockResolvedValue({ messages: [] });
  const view = render(<StaticEdition id="code" features={[...CODE, "autopilot", "oracle"]}><FolderView folder="Website" /></StaticEdition>);
  await act(async () => {});
  expect(screen.queryByRole("tab", { name: "Flows" })).not.toBeInTheDocument();
  view.rerender(<StaticEdition id="full" features={CODE}><FolderView folder="Website" /></StaticEdition>);
  expect(screen.getByRole("tab", { name: "Flows" })).toBeVisible();
  view.rerender(<StaticEdition id="full" features={[...CODE.filter(f => f !== "autopilot"), "oracle"]}><FolderView folder="Website" /></StaticEdition>);
  expect(screen.queryByRole("tab", { name: "Flows" })).not.toBeInTheDocument();
});
