import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, HistoryPr, PrHistory as History } from "./api";
import { PrHistory, releaseGroups } from "./PrHistory";

vi.mock("./api", () => ({ api: { prHistory: vi.fn() } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const pr = (number: number, p: Partial<HistoryPr> = {}): HistoryPr => ({ repo: "o/duckterm", number, title: `PR ${number}`, url: `https://github.com/o/duckterm/pull/${number}`, state: "merged", draft: 0, author: "me", head: `b${number}`, base: "main", created_at: 1, updated_at: 1, merged_at: 1_000 + number, release: null, session: null, session_key: null, ...p });
const RELEASES: History["releases"] = { "o/duckterm": { "v0.4.249": 5_000, "v0.4.250": 9_000 } };

it("groups merges by the release that shipped them, unreleased first, and lists a repository without releases by date", () => {
  const groups = releaseGroups([pr(9), pr(8, { release: "v0.4.250" }), pr(7, { release: "v0.4.249" }), pr(6, { release: "v0.4.250" }), pr(2, { repo: "o/kaho" })], RELEASES);
  expect(groups.map(g => [g.title, g.rows.map(r => r.number)])).toEqual([
    ["Merged, not released yet", [9]], ["v0.4.250", [8, 6]], ["v0.4.249", [7]], ["o/kaho", [2]],
  ]);
});

it("shows open PRs and the merges in range, reloads for a new range, and filters by repository", async () => {
  vi.mocked(api.prHistory).mockResolvedValue({ open: [pr(12, { state: "open", session: "ui-dev" })], merged: [pr(10, { release: "v0.4.250" }), pr(3, { repo: "o/kaho" })], repos: [], releases: RELEASES, problem: null });
  await act(async () => { render(<PrHistory onBack={() => undefined} />); });
  expect(api.prHistory).toHaveBeenCalledWith(7);
  expect(within(screen.getByRole("region", { name: "Open" })).getByRole("listitem")).toHaveTextContent(/^#12PR 12.*duckterm · ui-dev$/);
  expect(screen.getByText(/merged in 7 days/).textContent).toBe("2 merged in 7 days · 1 release · 0 not released yet");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "30 days" })); });
  expect(api.prHistory).toHaveBeenLastCalledWith(30);
  fireEvent.click(within(screen.getByRole("group", { name: "Repository" })).getByRole("button", { name: "kaho" }));
  expect(screen.getAllByRole("region").map(r => r.getAttribute("aria-label"))).toEqual(["Pull request history", "Open", "o/kaho"]);
});

it("says why GitHub couldn't be read, and keeps a failed repository's saved rows", async () => {
  vi.mocked(api.prHistory).mockResolvedValue({ open: [], merged: [pr(4, { release: "v0.4.249" })], repos: [{ repo: "o/duckterm", synced_at: 1, error: "GitHub rate limit reached; status will refresh later" }], releases: RELEASES, problem: "Reconnect the GitHub connector to see pull request status" });
  await act(async () => { render(<PrHistory onBack={() => undefined} />); });
  expect(screen.getByRole("alert")).toHaveTextContent("Reconnect the GitHub connector");
  expect(screen.getByText(/o\/duckterm: GitHub rate limit reached/)).toHaveTextContent("Showing what was saved before.");
  expect(screen.getByRole("region", { name: "v0.4.249" })).toHaveTextContent("PR 4");
});
