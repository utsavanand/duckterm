import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type DiffFile, type ReviewCard, type ReviewDiff, type ReviewHeader } from "../../api";
import { StaticEdition } from "../../edition";
import { ReviewWorkspace } from "../ReviewWorkspace";
import { forgetOpenedReviews } from "./ReviewV2";

vi.mock("../../api", () => ({ api: {
  reviewHeader: vi.fn(), reviewDiff: vi.fn(), markViewed: vi.fn(), reviewCards: vi.fn(), reviewChat: vi.fn(), reviewAsk: vi.fn(),
  reviewSend: vi.fn(), reviewDraft: vi.fn(), regenerateCards: vi.fn(), reviewGithub: vi.fn(), releases: vi.fn(), archmap: vi.fn(), compareReleases: vi.fn(),
} }));

const header: ReviewHeader = {
  repo: "/Users/me/entourage", repo_name: "entourage", github: "o/entourage", ref: "9", branch: "feat/ai-connections", base: "main",
  base_sha: "20fd0de1111", head_sha: "9fc926e2222", commits: 1, previous_head: null,
  pr: { number: 9, title: "Verified AI connections", body: "", url: "https://github.com/o/entourage/pull/9", state: "open", draft: false, author: "bot", head: "feat/ai-connections", head_sha: "9fc926e2222", base: "main", merge_commit_sha: null, merged_at: null, updated_at: null, created_at: null },
  row: { status: "conflict", label: "Conflict with base", checks: null, size: { files: 3, additions: 30, deletions: 3 } } as unknown as ReviewHeader["row"],
  session: { key: "s-main", name: "main", progress: null },
};
const file = (path: string, extra: Partial<DiffFile> = {}): DiffFile => ({
  path, old_path: null, status: "modified", binary: false, additions: 2, deletions: 1, truncated: false, total_lines: 4,
  hunks: [{ header: "message SetApiKeyRequest {", old_start: 112, old_lines: 2, new_start: 112, new_lines: 3, lines: [
    { kind: " ", text: "  string user_id = 1;" }, { kind: "-", text: "  string provider = 2;  // gemini | openai" },
    { kind: "+", text: "  string provider = 2;  // gemini | openai | claude" }, { kind: "+", text: "  string api_key = 3;" }] }],
  bucket: "read", bucket_rule: "read", rules: [], hash: `hash-${path}`, viewed: false, stale: false, changed_since: null, whitespace_only: false, ...extra,
});
const diff: ReviewDiff = { base_sha: "20fd0de1111", head_sha: "9fc926e2222", since: null, whitespace: true,
  files: [file("shared/proto/auth.proto"), file("backend/entourage/services/auth_service.py"), file("backend/entourage/services/ai_connection.py", { status: "added", additions: 69, deletions: 0 })],
  counts: { high: 0, read: 3, skim: 0, viewed: 0, changed_since: 0 } };
const release: ReviewCard = { id: "release", number: 9, title: "Release impact", status: "ready", data: { low_risk: "false", condition: "", verdict: "", checks: [
  { name: "Conflict with base", hits: [], status: "fail", note: "" }, { name: "Security or credential path", hits: [], status: "pass", note: "" },
  { name: "Schema or data path", hits: [], status: "pass", note: "" }, { name: "Installer, updater or build path", hits: [], status: "pass", note: "" }] } };

beforeEach(() => {
  vi.mocked(api.reviewHeader).mockResolvedValue(header);
  vi.mocked(api.reviewDiff).mockResolvedValue(diff);
  vi.mocked(api.reviewCards).mockResolvedValue({ head_sha: "9fc926e2222", stale: false, running: false, cards: [release] });
  vi.mocked(api.reviewChat).mockResolvedValue({ messages: [], suggestions: [] });
  vi.mocked(api.releases).mockResolvedValue({ releases: [], maps: {}, touched: [], shipped: null });
  localStorage.clear();
});
afterEach(() => { cleanup(); vi.resetAllMocks(); forgetOpenedReviews(); });

function open() {
  render(<StaticEdition features={["pr_review", "review_v2"]}><ReviewWorkspace repo={header.repo} target="9" onBack={vi.fn()} /></StaticEdition>);
}

it("shows the five boards behind the flag, with chat folded until asked for", async () => {
  open();
  const tabs = await screen.findByRole("tablist", { name: "Review views" });
  expect(within(tabs).getAllByRole("tab").map(tab => tab.textContent?.replace(/\d+\/\d+/, ""))).toEqual(["Mapwhole PR", "Changes", "Files", "Release readinessnot ready", "History"]);
  expect(screen.queryByRole("complementary", { name: "Review chat" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Chat/ }));
  expect(await screen.findByRole("complementary", { name: "Review chat" })).toBeInTheDocument();
});

it("lists files in folders and asks about the clicked line with that line quoted", async () => {
  vi.mocked(api.reviewAsk).mockResolvedValue({ q: "", a: "Claude becomes a valid provider.", citations: [{ path: "backend/entourage/models/api_key.py", line: 19 }], hunk: null, files: [], at: 1 });
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  const tree = await screen.findByRole("navigation", { name: "Changed files" });
  expect(within(tree).getByRole("button", { name: /backend\/entourage\/services/ })).toHaveTextContent("2 · +71 −1");
  fireEvent.click(within(tree).getByRole("button", { name: /auth\.proto/ }));
  fireEvent.click(screen.getAllByRole("button", { name: "Line 113" })[0]);
  const ask = screen.getByRole("textbox", { name: "Question about the selected lines" });
  fireEvent.change(ask, { target: { value: "What else must accept claude?" } });
  fireEvent.submit(ask.closest("form")!);
  expect(await screen.findByText("Claude becomes a valid provider.")).toBeInTheDocument();
  const sent = vi.mocked(api.reviewAsk).mock.calls[0][2];
  expect(sent.question).toBe("What else must accept claude?");
  expect(sent.hunk).toBe("shared/proto/auth.proto:113\n-  string provider = 2;  // gemini | openai\n+  string provider = 2;  // gemini | openai | claude");
});

it("collects line notes into the request-changes review", async () => {
  vi.mocked(api.reviewGithub).mockResolvedValue({ id: 1, url: "u", state: "CHANGES_REQUESTED" });
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(screen.getAllByRole("button", { name: "Line 114" })[0]);
  fireEvent.click(screen.getByRole("button", { name: "Note for the author" }));
  const note = screen.getByRole("textbox", { name: "Note for the author" });
  fireEvent.change(note, { target: { value: "api_key needs a length cap" } });
  fireEvent.submit(note.closest("form")!);
  fireEvent.click(screen.getByRole("button", { name: "Request changes · 1 note" }));
  const body = screen.getByRole("textbox", { name: "Review body" }) as HTMLTextAreaElement;
  expect(body.value).toBe("Changes requested in 1 line comment.");
  expect(screen.getByRole("list", { name: "Line comments" })).toHaveTextContent("backend/entourage/services/ai_connection.py:114 api_key needs a length cap");
  fireEvent.click(screen.getByRole("button", { name: "Post as review" }));
  // The note goes as a comment on its line, not as text in the body.
  expect(api.reviewGithub).toHaveBeenCalledWith(header.repo, "9", { event: "REQUEST_CHANGES", body: body.value,
    notes: [{ path: "backend/entourage/services/ai_connection.py", from: 114, to: 114, text: "api_key needs a length cap", side: "RIGHT" }] });
  expect(await screen.findByText("Changes requested on GitHub with 1 line comment.")).toBeInTheDocument();
});

it("shows GitHub's refusal in the request-changes dialog instead of closing it", async () => {
  vi.mocked(api.reviewGithub).mockRejectedValue(new Error("Can not request changes on your own pull request"));
  open();
  fireEvent.click(await screen.findByRole("button", { name: "Request changes" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Review body" }), { target: { value: "Please fix" } });
  fireEvent.click(screen.getByRole("button", { name: "Post as review" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("GitHub refused the review: Can not request changes on your own pull request");
  expect(screen.getByRole("textbox", { name: "Review body" })).toBeInTheDocument();
});

it("requests changes from My notes", async () => {
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(screen.getAllByRole("button", { name: "Line 112" })[0]);
  fireEvent.click(screen.getByRole("button", { name: "Note for the author" }));
  const note = screen.getByRole("textbox", { name: "Note for the author" });
  fireEvent.change(note, { target: { value: "old comment is wrong" } });
  fireEvent.submit(note.closest("form")!);
  fireEvent.click(screen.getByRole("button", { name: /Chat · notes 1/ }));
  fireEvent.click(screen.getByRole("button", { name: "My notes · 1" }));
  fireEvent.click(screen.getByRole("button", { name: "Request changes with 1 note" }));
  expect(screen.getByRole("textbox", { name: "Review body" })).toHaveValue("Changes requested in 1 line comment.");
});

it("leaves the viewed mark alone when v is pressed on another tab", async () => {
  vi.mocked(api.markViewed).mockResolvedValue(undefined as never);
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(screen.getByRole("tab", { name: /Map/ }));
  fireEvent.keyDown(window, { key: "v" });
  fireEvent.keyDown(window, { key: "j" });
  expect(api.markViewed).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("tab", { name: /Files/ }));
  fireEvent.keyDown(window, { key: "v" });
  expect(api.markViewed).toHaveBeenCalledTimes(1);
});

it("names where you are in the crumb", async () => {
  withDesign(); open();
  const crumb = await screen.findByLabelText("Where you are");
  expect(crumb).toHaveTextContent("PR #9");
  fireEvent.click(within(screen.getByRole("img", { name: /Map of the system/ })).getByRole("button", { name: "Key check: 1 files" }));
  expect(crumb.textContent).toBe("PR #9Key checkai_connection.py");
});

it("opens a cited file from an inline answer", async () => {
  Element.prototype.scrollIntoView = vi.fn();  // jsdom has no layout
  vi.mocked(api.reviewAsk).mockResolvedValue({ q: "", a: "See the service.", citations: [{ path: "backend/entourage/services/auth_service.py", line: 113 }], hunk: null, files: [], at: 1 });
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  const tree = await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(within(tree).getByRole("button", { name: /auth\.proto/ }));
  fireEvent.click(screen.getAllByRole("button", { name: "Line 113" })[0]);
  fireEvent.submit(screen.getByRole("textbox", { name: "Question about the selected lines" }).closest("form")!);
  fireEvent.click(await screen.findByRole("button", { name: "backend/entourage/services/auth_service.py:113" }));
  expect(screen.getByText("backend/entourage/services/auth_service.py", { selector: ".rv2-fname" })).toBeInTheDocument();
});

it("says above the diff who calls the file from outside it and which tests are named for it", async () => {
  const blast: ReviewCard = { id: "blast", number: 4, title: "Blast radius", status: "ready", data: { symbols: [
    { symbol: "set_api_key", kind: "function", path: "backend/entourage/services/auth_service.py", line: 20, change: "changed", callers_in_diff: [], callers_outside: ["gateway/handlers/auth.go", "backend/chat.py"], outside_count: 2, tested: false }],
    diagram: "", index: { base_files: 1, head_files: 1 }, limits: "", consequence: "", risks: [], model_status: "ready", verdict: "" } };
  const tests: ReviewCard = { id: "tests", number: 6, title: "Tests", status: "ready", data: { coverage: [], gaps: [], suggested: [], slop: [], report: null, gate: null,
    existing_tests: { "backend/entourage/services/auth_service.py": ["backend/tests/test_auth_service.py"] } } };
  vi.mocked(api.reviewCards).mockResolvedValue({ head_sha: "9fc926e2222", stale: false, running: false, cards: [release, blast, tests] });
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  const tree = await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(within(tree).getByRole("button", { name: /auth_service\.py/ }));
  const strip = document.querySelector(".rv2-ctx")!;
  expect(strip).toHaveTextContent("Called from outside the diff: gateway/handlers/auth.go, backend/chat.py");
  expect(strip).toHaveTextContent("No test reaches set_api_key");
  expect(strip).toHaveTextContent("Tests named for it: test_auth_service.py");
});

const sentMerge = { head: "9fc926e2222", card: "release", row: "merge", to: "inbox" as const, session: "s-main", message_id: "m1", url: null, text: "Rebase it", at: 5 };

it("keeps a sent fix request on its row and in the chat log after a reload", async () => {
  vi.mocked(api.reviewChat).mockResolvedValue({ messages: [], suggestions: [], sent: [sentMerge] });
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Release readiness/ }));
  expect(await screen.findByText("Sent to main · waiting")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Ask main to fix →" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Chat · notes/ }));
  const rail = screen.getByRole("complementary", { name: "Review chat" });
  expect(within(rail).getByText("chat uses main's session digest")).toBeInTheDocument();
  expect(await within(rail).findByText("Rebase it")).toBeInTheDocument();
  expect(within(rail).getByText("Sent to main · waiting")).toBeInTheDocument();
});

it("sends a blocking readiness item to the authoring session's inbox in one click", async () => {
  vi.mocked(api.reviewSend).mockResolvedValue({ delivered: "inbox", message_id: "m1", session: "s-main", record: sentMerge });
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Release readiness/ }));
  expect(await screen.findByText("Not ready to release")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Ask main to fix →" }));
  const text = screen.getByRole("textbox", { name: "Fix request" }) as HTMLTextAreaElement;
  expect(text.value).toContain("Rebase feat/ai-connections onto main");
  // The draft takes the chat composer's place: one composer, not two.
  expect(screen.queryByRole("textbox", { name: "Ask about this pull request" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Send to main" }));
  expect(await screen.findAllByText("Sent to main · waiting")).toHaveLength(2);
  expect(api.reviewSend).toHaveBeenCalledWith(header.repo, "9", { card: "release", row: "merge", items: [text.value], session: "s-main" });
  expect(screen.getByRole("textbox", { name: "Ask about this pull request" })).toBeInTheDocument();
});

const design: ReviewCard = { id: "design", number: 11, title: "Design", status: "ready", data: {
  scope: "API keys and the model path", columns: ["Contract", "Backend", "Outside"],
  components: [
    { id: "proto", label: "Auth contract", sub: "shared/proto", column: 0, files: ["shared/proto/auth.proto"], external: false, additions: 2, deletions: 1, new: false },
    { id: "auth", label: "Auth service", sub: "services/auth_service", column: 1, files: ["backend/entourage/services/auth_service.py"], external: false, additions: 2, deletions: 1, new: false },
    { id: "check", label: "Key check", sub: "services/ai_connection", column: 1, files: ["backend/entourage/services/ai_connection.py"], external: false, additions: 69, deletions: 0, new: true },
    { id: "ext", label: "Provider APIs", sub: "external", column: 2, files: [], external: true, additions: 0, deletions: 0, new: false },
  ],
  edges: [{ from: "proto", to: "auth" }, { from: "auth", to: "check" }, { from: "check", to: "ext" }],
  changes: [
    { category: "New capability", problem: "A wrong key was saved anyway.", solution: "Check the key with one live call before saving", files: ["backend/entourage/services/ai_connection.py", "backend/entourage/services/auth_service.py"], components: ["auth", "check"] },
    { category: "Side effects", problem: "", solution: "Claude's default model changes for every caller", files: ["shared/proto/auth.proto"], components: ["proto"] },
  ],
  boxes: [
    { id: "svc", title: "AuthService", column: 1, state: "same", items: [{ state: "changed", before: "SetApiKey: format check", after: "SetApiKey: live check" }, { state: "removed", before: "_validate_provider_key", after: "" }] },
    { id: "chk", title: "Key check", column: 1, state: "added", items: [{ state: "added", before: "", after: "check_api_key" }] },
  ],
  box_edges: [{ from: "svc", to: "chk", state: "added" }], verdict: "4 parts · 2 changes",
} };
function withDesign() {
  vi.mocked(api.reviewCards).mockResolvedValue({ head_sha: "9fc926e2222", stale: false, running: false, cards: [release, design] });
}

it("offers only changes with a place on the map as map chips", async () => {
  const changes = [...(design.data!.changes as unknown[]),
    { category: "Supporting files", problem: "Tests", solution: "test_ai_connection.py", files: [], components: ["check"] },
    { category: "Fix and hardening", problem: "", solution: "Logs only the exception class", files: [], components: [] }];
  vi.mocked(api.reviewCards).mockResolvedValue({ head_sha: "9fc926e2222", stale: false, running: false, cards: [release, { ...design, data: { ...design.data, changes } }] });
  open();
  await screen.findByRole("img", { name: /Map of the system/ });
  expect([...document.querySelectorAll(".rv2-chips button")].map(el => el.textContent)).toEqual(["Check the key with one live call before saving", "Claude's default model changes for every caller"]);
});

it("draws the map from the design card and opens a part's files from it", async () => {
  withDesign(); open();
  const map = await screen.findByRole("img", { name: /Map of the system/ });
  expect(within(map).getByRole("button", { name: "Key check: 1 files" })).toBeInTheDocument();
  expect(within(map).getByLabelText("Provider APIs, unchanged")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check the key with one live call before saving" }));
  expect(screen.getByRole("button", { name: "Check the key with one live call before saving" })).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(within(map).getByRole("button", { name: "Key check: 1 files" }));
  expect(screen.getByRole("tab", { name: /Files/ })).toHaveAttribute("aria-selected", "true");
  expect(await screen.findByText("Key check", { selector: ".rv2-filter span" })).toBeInTheDocument();
  expect(screen.getByText("backend/entourage/services/ai_connection.py", { selector: ".rv2-fname" })).toBeInTheDocument();
});

it("lists changes as problem and solution under their category, without file names", async () => {
  withDesign(); open();
  fireEvent.click(await screen.findByRole("tab", { name: /Changes/ }));
  const created = screen.getByRole("region", { name: "New capability" });
  expect(created).toHaveTextContent("ProblemA wrong key was saved anyway.");
  expect(created).toHaveTextContent("SolutionCheck the key with one live call before saving");
  expect(created).not.toHaveTextContent("ai_connection.py");
  expect(screen.getByRole("region", { name: "Side effects" })).toHaveTextContent("Not stated in the PR");
  fireEvent.click(within(created).getByRole("button"));
  expect(screen.getByRole("tab", { name: /Files/ })).toHaveAttribute("aria-selected", "true");
});

it("groups files by change and says which changes touch the open file", async () => {
  withDesign(); open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(screen.getByRole("button", { name: "Changes" }));
  const tree = screen.getByRole("navigation", { name: "Changed files" });
  expect([...tree.querySelectorAll(".rv2-dir.static .nm")].map(el => el.textContent)).toEqual(["Check the key with one live call before saving", "Claude's default model changes for every caller"]);
  fireEvent.click(within(tree).getByRole("button", { name: /auth\.proto/ }));
  expect(screen.getByText(/Changes here/)).toHaveTextContent("Changes here: Claude's default model changes for every caller");
});

it("shows the design before and after the PR, and the delta", async () => {
  withDesign(); open();
  fireEvent.click(await screen.findByRole("tab", { name: "History" }));
  const after = screen.getByRole("img", { name: "Design after this PR" });
  expect(after).toHaveTextContent("+ check_api_key");
  expect(after).toHaveTextContent("~ SetApiKey: live check");
  expect(screen.getByText("Added · 1")).toBeInTheDocument();
  expect(screen.getByText("AuthService: SetApiKey: format check → SetApiKey: live check")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Before/ }));
  const before = screen.getByRole("img", { name: "Design before this PR" });
  expect(before).toHaveTextContent("SetApiKey: format check");
  expect(before).toHaveTextContent("_validate_provider_key");
  expect(before).not.toHaveTextContent("Key check");
});

it("collects line notes in the chat's My notes view", async () => {
  open();
  fireEvent.click(await screen.findByRole("tab", { name: /Files/ }));
  await screen.findByRole("navigation", { name: "Changed files" });
  fireEvent.click(screen.getAllByRole("button", { name: "Line 114" })[0]);
  fireEvent.click(screen.getByRole("button", { name: "Note for the author" }));
  const note = screen.getByRole("textbox", { name: "Note for the author" });
  fireEvent.change(note, { target: { value: "cap the key length" } });
  fireEvent.submit(note.closest("form")!);
  fireEvent.click(screen.getByRole("button", { name: /Chat · notes 1/ }));
  fireEvent.click(screen.getByRole("button", { name: "My notes · 1" }));
  const rail = screen.getByRole("complementary", { name: "Review chat" });
  expect(within(rail).getByText("cap the key length")).toBeInTheDocument();
  expect(within(rail).getByRole("button", { name: "backend/entourage/services/ai_connection.py:114" })).toBeInTheDocument();
  fireEvent.click(within(rail).getByRole("button", { name: "Remove" }));
  expect(within(rail).queryByText("cap the key length")).toBeNull();
  expect(screen.getByRole("button", { name: "My notes" })).toBeInTheDocument();
});

function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (cause: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

it("opens a pull request with named steps, then lands on Files while cards are written", async () => {
  const head = deferred<ReviewHeader>(), changes = deferred<ReviewDiff>();
  vi.mocked(api.reviewHeader).mockReturnValue(head.promise);
  vi.mocked(api.reviewDiff).mockReturnValue(changes.promise);
  vi.mocked(api.reviewCards).mockResolvedValue({ head_sha: "9fc926e2222", stale: false, running: true, cards: [release, { ...release, id: "intent", status: "pending" }] });
  open();
  const loader = screen.getByRole("status", { name: "Opening #9" });
  const step = (name: string) => within(loader).getByText(name).closest("li")!;
  expect(step("Pull request from GitHub")).toHaveClass("is-run");
  expect(step("Diff against the base branch")).toHaveClass("is-wait");
  expect(screen.getByRole("tab", { name: /Files/ })).toBeDisabled();
  head.resolve(header);
  expect(await within(loader).findByText("Diff against main")).toBeInTheDocument();
  expect(step("Pull request from GitHub")).toHaveClass("is-ok");
  expect(step("Diff against main")).toHaveClass("is-run");
  changes.resolve(diff);
  expect(await screen.findByRole("tab", { name: /Files/ })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("status", { name: "Opening #9" })).toBeNull();
  expect(screen.getByText("Review cards 1 of 2")).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /Map/ })).toHaveTextContent("1/2");
});

it("shows a pull request opened before at once, and says when it is up to date", async () => {
  open();
  expect(await screen.findByText(/Up to date/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /Files/ }));
  cleanup();
  const head = deferred<ReviewHeader>();
  vi.mocked(api.reviewHeader).mockReturnValue(head.promise);
  open();
  // No loader: the copy from the first visit is on screen while it refreshes.
  expect(screen.queryByRole("status", { name: "Opening #9" })).toBeNull();
  expect(screen.getByRole("heading", { name: "#9 Verified AI connections" })).toBeInTheDocument();
  expect(screen.getByText("Updating…")).toBeInTheDocument();
  // It reopens on the tab that was open when the owner left.
  expect(screen.getByRole("tab", { name: /Files/ })).toHaveAttribute("aria-selected", "true");
  head.resolve(header);
  expect(await screen.findByText(/Up to date/)).toBeInTheDocument();
});

it("names the step that failed and retries it", async () => {
  vi.mocked(api.reviewHeader).mockRejectedValueOnce(new Error("GitHub did not answer: gh is signed out"));
  open();
  const loader = await screen.findByRole("status", { name: "Opening #9" });
  const failed = (await within(loader).findByText("GitHub did not answer: gh is signed out")).closest("li")!;
  expect(failed).toHaveClass("is-fail");
  fireEvent.click(within(loader).getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("tab", { name: /Map/ })).toBeEnabled();
  expect(api.reviewHeader).toHaveBeenCalledTimes(2);
});

it("keeps the copy on screen when the branch moved, until asked to show the new commits", async () => {
  open();
  expect(await screen.findByText(/Up to date/)).toBeInTheDocument();
  cleanup();
  const moved = { ...header, head_sha: "aaaa1111bbbb", commits: 2 };
  vi.mocked(api.reviewHeader).mockResolvedValue(moved);
  open();
  const strip = await screen.findByText("New commits on this branch since you opened it");
  expect(screen.getByText("head 9fc926e")).toBeInTheDocument();
  fireEvent.click(within(strip.parentElement!).getByRole("button", { name: "Show them" }));
  expect(await screen.findByText("head aaaa111")).toBeInTheDocument();
  expect(screen.queryByText("New commits on this branch since you opened it")).toBeNull();
});
