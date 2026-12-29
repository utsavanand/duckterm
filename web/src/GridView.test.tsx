import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { GridView } from "./GridView";
import type { SessionView } from "./types";
vi.mock("./Terminal", () => ({ Terminal: ({ sessionKey }: { sessionKey: string }) => <input aria-label={`Terminal ${sessionKey}`} /> }));
afterEach(cleanup);
it("searches folders, opens unpinned sessions, preserves the grid and drafts, and closes search before Focus", () => {
  const rows = ["main", "qa", "ui", "job"].map(key => ({ key, label: key, state: "idle", group: key === "job" ? "PrepTrack" : "DuckTerm", pinned: key !== "job", ptyOwned: true } as SessionView));
  const close = vi.fn(), pin = vi.fn();
  function View() {
    const [target, setTarget] = useState<{ key: string; revision: number } | null>(null);
    return <GridView title="Focus" focus agents={rows.slice(0, 3)} searchSessions={rows} focusTarget={target}
      onFocusSession={key => setTarget({ key, revision: (target?.revision ?? 0) + 1 })} onPin={pin}
      folders={[]} themeFor={() => "dark"} onClose={close} onSwitchFolder={() => undefined} />;
  }
  render(<View />);
  expect(screen.queryByRole("button", { name: "Show all agents" })).not.toBeInTheDocument();
  const terminal = screen.getByRole("textbox", { name: "Terminal main" });
  fireEvent.change(terminal, { target: { value: "unsent draft" } });
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Search Focus sessions" }));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "PrepTrack" } });
  expect(screen.queryByRole("button", { name: /main.*Pinned/ })).not.toBeInTheDocument();
  fireEvent.keyDown(screen.getByRole("searchbox"), { key: "Escape" });
  expect(close).not.toHaveBeenCalled();
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Search Focus sessions" }));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "PrepTrack" } });
  fireEvent.keyDown(screen.getByRole("searchbox"), { key: "Enter" });
  expect(screen.getByRole("textbox", { name: "Terminal job" })).toBeVisible();
  expect(terminal).not.toBeVisible();
  expect(pin).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Show all agents" }));
  expect(screen.getByRole("textbox", { name: "Terminal main" })).toBe(terminal);
  expect(terminal).toHaveValue("unsent draft");
  expect(screen.queryByRole("button", { name: "Show all agents" })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Terminal job" })).not.toBeInTheDocument();
});

it("keeps dock chips adding a pane to the grid", () => {
  const rows = ["first", "second", "third", "docked"].map(key => ({ key, label: key, state: "idle", pinned: true, ptyOwned: true } as SessionView));
  const focusSession = vi.fn();
  render(<GridView title="Focus" focus agents={rows} folders={[]} themeFor={() => "dark"}
    onFocusSession={focusSession} onClose={() => undefined} onSwitchFolder={() => undefined} />);
  expect(screen.queryByRole("textbox", { name: "Terminal docked" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "docked" }));
  expect(screen.getByRole("textbox", { name: "Terminal docked" })).toBeVisible();
  expect(screen.getAllByRole("textbox")).toHaveLength(4);
  expect(focusSession).not.toHaveBeenCalled();
});

it("keeps the Focus arrangement after leaving Focus and coming back", () => {
  localStorage.removeItem("rd.grid.test-focus");
  const rows = ["first", "second", "third", "fourth"].map(key => ({ key, label: key, state: "idle", pinned: true, ptyOwned: true } as SessionView));
  const focus = () => <GridView title="Focus" focus storageKey="rd.grid.test-focus" agents={rows} folders={[]} themeFor={() => "dark"}
    onFocusSession={() => undefined} onClose={() => undefined} onSwitchFolder={() => undefined} />;
  const first = render(focus());
  fireEvent.click(screen.getByRole("button", { name: "fourth" }));
  fireEvent.click(within(screen.getByRole("textbox", { name: "Terminal first" }).closest(".rd-grid-tile")! as HTMLElement).getByTitle("Collapse to the dock"));
  const arranged = screen.getAllByRole("textbox").map(t => t.getAttribute("aria-label"));
  expect(arranged).toEqual(["Terminal second", "Terminal third", "Terminal fourth"]);
  first.unmount();
  render(focus());
  expect(screen.getAllByRole("textbox").map(t => t.getAttribute("aria-label"))).toEqual(arranged);
  expect(screen.getByRole("button", { name: "first" })).toBeInTheDocument();
  localStorage.removeItem("rd.grid.test-focus");
});

it("locks Desk layout changes while retaining terminals and unavailable slots", () => {
  const rows = [{ key: "first", label: "first", state: "idle", ptyOwned: true } as SessionView];
  const change = vi.fn();
  const saved = { tree: { type: "split" as const, dir: "row" as const, children: [{ type: "leaf" as const, key: "first" }, { type: "leaf" as const, key: "offline" }], weights: [1, 2] }, docked: [] };
  render(<GridView title="Release desk" focus deskLayout={saved} onDeskLayout={change} locked agents={rows} folders={[]} themeFor={() => "dark"} onClose={() => undefined} onSwitchFolder={() => undefined} />);
  expect(screen.getByRole("textbox", { name: "Terminal first" })).toBeVisible();
  expect(screen.getByText("Agent unavailable")).toBeVisible();
  expect(screen.getByTitle("Collapse to the dock")).toBeDisabled();
  expect(screen.getByTitle("Reset the arrangement to an even layout")).toBeDisabled();
  fireEvent.click(screen.getByTitle("Collapse to the dock"));
  expect(change).not.toHaveBeenCalled();
});
