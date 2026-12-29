import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useDesks } from "./useDesks";
import { initialDesks } from "./deskState";
import { DESKS_STORAGE_KEY } from "./deskStorage";
vi.mock("./edition", () => ({ useFeature: () => false }));
vi.mock("./deskWindows", () => ({ canFloatDesks: () => false, deskWindow: vi.fn() }));
afterEach(() => { cleanup(); localStorage.clear(); delete window.__rubbertermDesktop; });
it("waits for loaded pins, initializes once and keeps offline slots", async () => {
  localStorage.setItem("rd.grid.focus.v2", JSON.stringify({ tree: { type: "leaf", key: "offline" }, docked: [] }));
  const { result, rerender } = renderHook(({ ready }) => useDesks(["local"], ready), { initialProps: { ready: false } });
  expect(result.current.state).toBeNull();
  rerender({ ready: true });
  await waitFor(() => expect(result.current.state?.desks[0].members).toEqual(["local", "offline"]));
  act(() => result.current.apply({ type: "rename", id: "first-desk", name: "Review" }));
  rerender({ ready: true });
  expect(result.current.state?.desks[0].name).toBe("Review");
  expect(JSON.parse(localStorage.getItem("rd.grid.focus.v2")!).tree.key).toBe("offline");
});
it("the main writer accepts own layout edits but rejects membership replacement from a window", () => {
  const initial = initialDesks(["one"], { tree: { type: "leaf", key: "one" }, docked: [] });
  localStorage.setItem(DESKS_STORAGE_KEY, JSON.stringify(initial));
  const { result } = renderHook(() => useDesks([], true));
  act(() => window.__ducktermUpdateDesk!({ ...initial.desks[0], name: "Saved by main", locked: true }));
  expect(result.current.state?.desks[0].name).toBe("Saved by main");
  const replacement = initialDesks(["other"], { tree: { type: "leaf", key: "other" }, docked: [] }).desks[0];
  expect(() => window.__ducktermUpdateDesk!(replacement)).toThrow("Dock the Desk");
  expect(result.current.state?.desks[0].members).toEqual(["one"]);
});
it("keeps an unreadable snapshot untouched", () => {
  localStorage.setItem(DESKS_STORAGE_KEY, "incomplete");
  const { result } = renderHook(() => useDesks(["one"], true));
  expect(result.current.unreadable).toBe(true);
  expect(localStorage.getItem(DESKS_STORAGE_KEY)).toBe("incomplete");
});
it("enforces the saved lock against stale child edits while allowing source, metrics and an explicit unlock", () => {
  const initial = initialDesks(["one", "two"], { tree: { type: "leaf", key: "one" }, docked: ["two"] });
  initial.desks[0].locked = true;
  localStorage.setItem(DESKS_STORAGE_KEY, JSON.stringify(initial));
  const { result } = renderHook(() => useDesks([], true));
  const original = initial.desks[0];
  const moved = { ...original, grid: { tree: { type: "leaf" as const, key: "two" }, docked: ["one"] } };
  for (const edit of [moved, { ...moved, locked: false }, { ...original, locked: false, browser: { ...original.browser, visible: false } }]) {
    expect(() => window.__ducktermUpdateDesk!(edit)).toThrow("Unlock the Desk");
    expect(JSON.parse(localStorage.getItem(DESKS_STORAGE_KEY)!)).toEqual(initial);
  }
  const viewing = { ...original, metrics: ["one"], browser: { visible: true, session: "two" } };
  act(() => window.__ducktermUpdateDesk!(viewing));
  expect(result.current.state?.desks[0]).toEqual(viewing);
  act(() => window.__ducktermUpdateDesk!({ ...viewing, locked: false }));
  act(() => window.__ducktermUpdateDesk!({ ...moved, locked: false }));
  expect(result.current.state?.desks[0].grid).toEqual(moved.grid);
});
