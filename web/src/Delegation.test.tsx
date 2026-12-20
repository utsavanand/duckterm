import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, Delegation as Item, DelegationState } from "./api";
import { Delegation } from "./Delegation";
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
  fireEvent.click(give);
  await waitFor(() => expect(api.giveDelegation).toHaveBeenCalledWith("Nourish", "Ship the outage fix.", 168));
  expect(await screen.findByRole("alert")).toHaveTextContent("Oracle already has a delegation for Nourish.");
  expect(screen.getByRole("button", { name: "Give delegation" })).toBeVisible(); // the form stays for a retry
});
