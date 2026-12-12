import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { StaticEdition } from "./edition";
import { FloatButton, FloatingMarker, FloatingPlaceholder, useFloatedAway } from "./floatingAgents";
import { ToastProvider } from "./ui";
import type { SessionView } from "./types";
const session = { key: "agent", label: "Agent", ptyOwned: true, state: "idle" } as SessionView;
function setup() {
  window.__rubbertermDesktop = { currentTarget: "local", targets: [{ id: "local", name: "This Mac" }], canFloatAgents: true };
  const postMessage = vi.fn().mockResolvedValue({ keys: [] });
  window.webkit = { messageHandlers: { agentWindow: { postMessage } } };
  return postMessage;
}
function Viewer() { return useFloatedAway("agent") ? <FloatingPlaceholder sessionKey="agent" /> : <div>Live terminal</div>; }
afterEach(() => { cleanup(); act(() => { window.dispatchEvent(new CustomEvent("floating-agents-changed", { detail: { keys: [] } })); }); delete window.webkit; delete window.__rubbertermDesktop; });
it("requires native support and the flag to offer floating", () => {
  setup();
  const view = render(<ToastProvider><StaticEdition features={[]}><FloatButton session={session} /></StaticEdition></ToastProvider>);
  expect(screen.queryByRole("button")).toBeNull(); view.unmount();
  delete window.webkit;
  render(<ToastProvider><StaticEdition features={["floating_agents"]}><FloatButton session={session} /></StaticEdition></ToastProvider>);
  expect(screen.queryByRole("button")).toBeNull();
});
it("removes the old viewer synchronously and only restores it after native docking", () => {
  const bridge = setup();
  render(<ToastProvider><StaticEdition features={["floating_agents"]}><Viewer /><FloatingMarker sessionKey="agent" /></StaticEdition></ToastProvider>);
  expect(screen.getByText("Live terminal")).toBeTruthy();
  act(() => { window.dispatchEvent(new CustomEvent("floating-agents-changed", { detail: { keys: ["agent"] } })); });
  expect(screen.queryByText("Live terminal")).toBeNull();
  expect(screen.getByLabelText("Floating window")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Dock here" }));
  expect(bridge).toHaveBeenCalledWith({ operation: "dock", key: "agent" });
  expect(screen.queryByText("Live terminal")).toBeNull();
  act(() => { window.dispatchEvent(new CustomEvent("floating-agents-changed", { detail: { keys: [] } })); });
  expect(screen.getByText("Live terminal")).toBeTruthy();
});
it("a child keeps its own viewer, and flag changes cannot duplicate an owned window", () => {
  setup();
  act(() => { window.dispatchEvent(new CustomEvent("floating-agents-changed", { detail: { keys: ["agent"] } })); });
  const view = render(<ToastProvider><StaticEdition features={[]}><Viewer /></StaticEdition></ToastProvider>);
  expect(screen.queryByText("Live terminal")).toBeNull(); view.unmount();
  window.__rubbertermDesktop!.floatingSession = "agent";
  render(<ToastProvider><StaticEdition features={["floating_agents"]}><Viewer /></StaticEdition></ToastProvider>);
  expect(screen.getByText("Live terminal")).toBeTruthy();
});
