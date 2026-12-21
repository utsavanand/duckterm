import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, Delegation as Item, DelegationState, RelayNote } from "./api";
import { Delegation } from "./Delegation";
import { closedLine } from "./RelayNotes";
import { TowerAgent } from "./tower";
vi.mock("./api", () => ({ api: { delegations: vi.fn(), giveDelegation: vi.fn(), takeDelegation: vi.fn() } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const NOW = 10_000_000_000;
const agents = [{ key: "k-ducky", label: "ducky" }, { key: "k-perf", label: "perf-dev" }] as TowerAgent[];
const item: Item = {
  id: "D1", folder: "duckterm-features", goal: "Keep feature PRs moving to merge.", status: "active", created_at: NOW - 3_600_000, expires_at: NOW + 3 * 86_400_000,
  reviews: [{
    at: NOW - 60_000, agents: 19, summary: "Two PRs are held up.",
    holdups: [
      { work: "#679", holding: "waiting on perf-dev's sign-off", agent: "perf-dev", text: "release-dev is waiting on your sign-off for #679.", did: "messaged" },
      { work: "#672", holding: "needs autopilot-dev's fix", agent: "autopilot-dev", text: "", did: "left", why: "autopilot-dev is working." },
      { work: "#641", holding: "needs a second phone", agent: "ducky", text: "Pair a second phone or tell ducky to ship without it.", did: "asked_owner" },
    ],
  }],
};
const state = (delegations: Item[]): DelegationState => ({ delegations, reviewing: [], folders: ["duckterm-features", "Nourish"], review_minutes: 30 });
const show = (onOpenTerminal = vi.fn()) => { render(<Delegation agents={agents} active now={NOW} onOpenTerminal={onOpenTerminal} />); return onOpenTerminal; };

it("shows what is held up, who was messaged and why the rest were left alone", async () => {
  vi.mocked(api.delegations).mockResolvedValue(state([item]));
  const onOpenTerminal = show();
  const section = await screen.findByRole("region", { name: "Delegation for duckterm-features" });
  const rows = within(section).getAllByRole("row").slice(1).map(r => within(r).getAllByRole("cell").map(c => c.textContent));
  expect(rows).toEqual([
    ["#679", "waiting on perf-dev's sign-off", "Messaged perf-devrelease-dev is waiting on your sign-off for #679.", "Messaged"],
    ["#672", "needs autopilot-dev's fix", "autopilot-dev is working.", "Left alone"],
    ["#641", "needs a second phone", "Put in Needs you, below.", "Asked you"],
  ]);
  expect(within(section).getByText("Pair a second phone or tell ducky to ship without it.")).toBeVisible();
  expect(within(section).getByText("Reviewed 19 agents. Messaged perf-dev. Put 1 in Needs you.")).toBeVisible();
  expect(within(section).getByText(/1 message sent/)).toBeVisible();
  fireEvent.click(within(section).getByRole("button", { name: "Open ducky" }));
  expect(onOpenTerminal).toHaveBeenCalledWith("k-ducky");
});

it("takes a delegation away and lists it as past", async () => {
  vi.mocked(api.delegations).mockResolvedValue(state([item]));
  vi.mocked(api.takeDelegation).mockImplementation(async () => { vi.mocked(api.delegations).mockResolvedValue(state([{ ...item, status: "taken" }])); });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Take away" }));
  expect(await screen.findByText(/You took it away\./)).toBeVisible();
  expect(api.takeDelegation).toHaveBeenCalledWith("D1");
  expect(screen.queryByRole("region", { name: "Delegation for duckterm-features" })).toBeNull();
});

it("gives a delegation only once a workspace and a goal are chosen, and shows a refusal", async () => {
  vi.mocked(api.delegations).mockResolvedValue(state([]));
  vi.mocked(api.giveDelegation).mockRejectedValue(new Error("Oracle already has a delegation for Nourish."));
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Give Oracle a delegation" }));
  const give = screen.getByRole("button", { name: "Give delegation" });
  fireEvent.change(screen.getByLabelText("What should Oracle drive?"), { target: { value: "Ship the outage fix." } });
  expect(give).toBeDisabled(); // no workspace yet
  fireEvent.change(screen.getByLabelText("Workspace"), { target: { value: "Nourish" } });
  fireEvent.change(screen.getByLabelText("For"), { target: { value: "7" } });
  // Every kind of decision is given unless the owner keeps one; pushing only when they add it.
  expect(screen.getAllByRole("checkbox").map(box => (box as HTMLInputElement).checked)).toEqual([true, true, true, false, false]); // its own code and pushes: only when ticked
  fireEvent.click(screen.getByRole("checkbox", { name: /Pushing its own branch and opening a pull request/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /Permission to run read-only commands/ }));
  fireEvent.click(give);
  await waitFor(() => expect(api.giveDelegation).toHaveBeenCalledWith("Nourish", "Ship the outage fix.", 168, ["choices", "disputes", "pushes"]));
  expect(await screen.findByRole("alert")).toHaveTextContent("Oracle already has a delegation for Nourish.");
  expect(screen.getByRole("button", { name: "Give delegation" })).toBeVisible(); // the form stays for a retry
});

it("lists what Oracle decided with its reason, and what it left for the owner", async () => {
  const decisions = [{ at: NOW - 120_000, agent: "ducky", session_key: "k-ducky", asked: "Fix the flaky test first, or the lint errors?", answer: "The flaky test first.", why: "QA is part-way through this branch." }];
  vi.mocked(api.delegations).mockResolvedValue({
    ...state([{ ...item, decisions, allow: ["choices", "pushes"], origins: ["https://github.com/owner/project.git"] }]),
    left: [{ delegation: "D1", agent: "perf-dev", session_key: "k-perf", asked: "Shall I push the branch?", why: "Questions about pushing, branches, merging, releasing, deleting, security and spending always come to you." }],
  });
  const onOpenTerminal = show();
  const section = await screen.findByRole("region", { name: "Delegation for duckterm-features" });
  const decided = within(section).getAllByRole("table")[1];
  expect(within(decided).getAllByRole("cell").slice(1, 3).map(c => c.textContent)).toEqual(["The flaky test first.", "QA is part-way through this branch."]);
  expect(within(decided).getAllByRole("cell")[0]).toHaveTextContent("Fix the flaky test first, or the lint errors?");
  expect(within(section).getByText(/1 decided for you/)).toBeVisible();
  expect(within(section).getByText("Needs you · 2")).toBeVisible();
  expect(within(section).getByText(/Oracle left it for you: Questions about pushing, branches/)).toBeVisible();
  expect(within(section).getByText("Pushes Oracle approves go only to https://github.com/owner/project.git")).toBeVisible();
  fireEvent.click(within(section).getByRole("button", { name: "Open perf-dev" }));
  expect(onOpenTerminal).toHaveBeenCalledWith("k-perf");
});

it("words a delegated answer as Oracle's decision, never as the owner's", () => {
  const note = { kind: "question", status: "answered", answered_by: "delegation D1", answer: "Duckterm Oracle, deciding for the owner…", decided: "The flaky test first.", why: "QA is part-way through this branch." } as RelayNote;
  expect(closedLine(note)).toBe("Decided by Oracle under delegation D1: The flaky test first. QA is part-way through this branch.");
});

it("keeps what Oracle decided readable after the delegation is taken away", async () => {
  const decisions = [{ at: NOW - 120_000, agent: "ducky", session_key: "k-ducky", asked: "Fix the flaky test first, or the lint errors?", answer: "The flaky test first.", why: "QA is part-way through this branch." }];
  vi.mocked(api.delegations).mockResolvedValue(state([{ ...item, status: "taken", decisions }]));
  show();
  fireEvent.click(await screen.findByText(/Oracle decided 1 thing for you\./));
  expect(within(screen.getByRole("table")).getAllByRole("cell").map(c => c.textContent)).toEqual(["ducky · " + new Date(NOW - 120_000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) + "Fix the flaky test first, or the lint errors?", "The flaky test first.", "QA is part-way through this branch."]);
});
