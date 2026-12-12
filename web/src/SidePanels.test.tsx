import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AgentsResizeHandle, clampAgentsWidth, useAgentsWidth } from "./SidePanels";

function resizeWindow(width: number) {
  act(() => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: width });
    window.dispatchEvent(new Event("resize"));
  });
}

beforeEach(() => { localStorage.clear(); resizeWindow(1440); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it.each([
  ["below the default", 100, 1440, 264],
  ["at 30%", 432, 1440, 432],
  ["past the 50% cap", 900, 1440, 720],
  ["below the wide default", 200, 1800, 286],
  ["cap on a window narrower than twice the default", 600, 500, 264],
])("clamps a width %s", (_, width, viewport, expected) => {
  expect(clampAgentsWidth(width, viewport)).toBe(expected);
});

it("narrows a saved width when the window shrinks and restores it when the window grows", () => {
  const { result } = renderHook(() => useAgentsWidth());
  act(() => result.current.set(700));
  expect(result.current.width).toBe(700);
  expect(localStorage.getItem("rd.agentsWidth")).toBe("700");
  resizeWindow(1200);
  expect(result.current.width).toBe(600);
  expect(result.current.max).toBe(600);
  resizeWindow(1440);
  expect(result.current.width).toBe(700);
});

it("clamps a persisted width outside the range and ignores garbage", () => {
  localStorage.setItem("rd.agentsWidth", "5000");
  expect(renderHook(() => useAgentsWidth()).result.current.width).toBe(720);
  localStorage.setItem("rd.agentsWidth", "12");
  expect(renderHook(() => useAgentsWidth()).result.current.width).toBe(264);
  localStorage.setItem("rd.agentsWidth", "wide");
  expect(renderHook(() => useAgentsWidth()).result.current.width).toBeNull();
});

it("resizes for the page when localStorage throws", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("denied"); });
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new Error("denied"); });
  const { result } = renderHook(() => useAgentsWidth());
  expect(result.current.width).toBeNull();
  act(() => result.current.set(500));
  expect(result.current.width).toBe(500);
  act(() => result.current.reset());
  expect(result.current.width).toBeNull();
});

function Harness() {
  return <AgentsResizeHandle agentsWidth={useAgentsWidth()} />;
}

it("steps by 16px with arrow keys and resets on double-click", () => {
  render(<Harness />);
  const handle = screen.getByRole("separator", { name: "Resize Agents panel" });
  expect(handle).toHaveAttribute("aria-orientation", "vertical");
  expect(handle).toHaveAttribute("aria-valuemin", "264");
  expect(handle).toHaveAttribute("aria-valuemax", "720");
  expect(handle).toHaveAttribute("aria-valuenow", "264");
  fireEvent.keyDown(handle, { key: "ArrowRight" });
  fireEvent.keyDown(handle, { key: "ArrowRight" });
  expect(handle).toHaveAttribute("aria-valuenow", "296");
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  expect(handle).toHaveAttribute("aria-valuenow", "280");
  expect(localStorage.getItem("rd.agentsWidth")).toBe("280");
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  fireEvent.keyDown(handle, { key: "ArrowLeft" });
  expect(handle).toHaveAttribute("aria-valuenow", "264");
  fireEvent.keyDown(handle, { key: "End" });
  expect(handle).toHaveAttribute("aria-valuenow", "720");
  fireEvent.doubleClick(handle);
  expect(handle).toHaveAttribute("aria-valuenow", "264");
  expect(localStorage.getItem("rd.agentsWidth")).toBeNull();
});
