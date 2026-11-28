import { cleanup, fireEvent, render, screen } from "@testing-library/react";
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
  fireEvent.click(screen.getByRole("button", { name: "▦ Grid" }));
  expect(screen.getByRole("textbox", { name: "Terminal main" })).toBe(terminal);
  expect(terminal).toHaveValue("unsent draft");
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
