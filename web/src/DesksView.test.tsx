import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DesksView } from "./DesksView";
import { Modal } from "./ui";
import { initialDesks } from "./deskState";
import type { SessionView } from "./types";
vi.mock("./Terminal", () => ({ Terminal: ({ sessionKey }: { sessionKey: string }) => <input aria-label={`Terminal ${sessionKey}`} /> }));
vi.mock("./edition", () => ({ useEdition: () => ({ has: () => true }), useFeature: () => true }));
vi.mock("./browserPane", () => ({ canBrowseInApp: () => true, BrowserPaneButton: () => null }));
vi.mock("./deskWindows", () => ({ canFloatDesks: () => false, deskWindow: vi.fn(), useFloatingDesks: () => [] }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); delete window.__rubbertermDesktop; delete window.webkit; });
it("minimizes a locked Desk browser without changing its saved layout, terminal draft or browser tabs", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  const postMessage = vi.fn().mockResolvedValue({ ok: true });
  window.webkit = { messageHandlers: { browserPane: { postMessage } } };
  window.__rubbertermDesktop = { currentTarget: "local", targets: [], canEmbedBrowser: true };
  const state = initialDesks(["one"], { tree: { type: "leaf", key: "one" }, docked: [] });
  state.desks[0].locked = true;
  const apply = vi.fn();
  render(<DesksView controller={{ state, error: "", unreadable: false, apply, save: vi.fn() }}
    sessions={[{ key: "one", label: "One", state: "idle", ptyOwned: true } as SessionView]} themeFor={() => "dark"} onClose={() => undefined} />);
  const terminal = screen.getByRole("textbox", { name: "Terminal one" });
  fireEvent.change(terminal, { target: { value: "unfinished command" } });
  await waitFor(() => expect(postMessage).toHaveBeenCalledWith(expect.objectContaining({ operation: "embed", key: "one" })));
  fireEvent.click(screen.getByRole("button", { name: "Minimize browser" }));
  expect(screen.queryByLabelText("Desk browser")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Restore browser" })).toBeEnabled();
  expect(postMessage).toHaveBeenCalledWith(expect.objectContaining({ operation: "unembed" }));
  expect(screen.getByRole("textbox", { name: "Terminal one" })).toBe(terminal);
  expect(terminal).toHaveValue("unfinished command");
  fireEvent.click(screen.getByRole("button", { name: "Restore browser" }));
  expect(screen.getByLabelText("Desk browser")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Restore browser" })).not.toBeInTheDocument();
  expect(apply).not.toHaveBeenCalled();
  expect(postMessage.mock.calls.map(([request]) => request.operation)).toEqual(["embed", "unembed", "embed"]);
});
it("suspends the native browser for nested menus and dialogs and restores the same source after the last overlay closes", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  const postMessage = vi.fn().mockResolvedValue({ ok: true });
  window.webkit = { messageHandlers: { browserPane: { postMessage } } };
  window.__rubbertermDesktop = { currentTarget: "local", targets: [], canEmbedBrowser: true };
  const state = initialDesks(["one"], { tree: { type: "leaf", key: "one" }, docked: [] });
  const controller = { state, error: "", unreadable: false, apply: vi.fn(), save: vi.fn() };
  const sessions = [{ key: "one", label: "One", state: "idle", ptyOwned: true } as SessionView];
  const view = (menu: boolean, modal: boolean) => <>
    <DesksView controller={controller} sessions={sessions} themeFor={() => "dark"} onClose={() => undefined} />
    {menu && <section className="rd-header-popup">Settings</section>}
    {modal && <Modal title="Review" onClose={() => undefined}><p>Dialog content</p></Modal>}
  </>;
  const { rerender } = render(view(false, false));
  const terminal = screen.getByRole("textbox", { name: "Terminal one" });
  fireEvent.change(terminal, { target: { value: "keep this draft" } });
  await waitFor(() => expect(postMessage).toHaveBeenLastCalledWith(expect.objectContaining({ operation: "embed", key: "one" })));
  rerender(view(true, false));
  await waitFor(() => expect(postMessage).toHaveBeenLastCalledWith(expect.objectContaining({ operation: "unembed" })));
  rerender(view(true, true));
  rerender(view(false, true));
  expect(postMessage.mock.calls.map(([request]) => request.operation)).toEqual(["embed", "unembed"]);
  rerender(view(false, false));
  await waitFor(() => expect(postMessage).toHaveBeenLastCalledWith(expect.objectContaining({ operation: "embed", key: "one" })));
  expect(postMessage.mock.calls.map(([request]) => request.operation)).toEqual(["embed", "unembed", "embed"]);
  expect(screen.getByRole("textbox", { name: "Terminal one" })).toBe(terminal);
  expect(terminal).toHaveValue("keep this draft");
  expect(controller.apply).not.toHaveBeenCalled();
});
