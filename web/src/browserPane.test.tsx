import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Terminal } from "@xterm/xterm";
import type { SessionView } from "./types";
import { BrowserPaneButton, browserWebURL, terminalBrowserLinkHandler, terminalBrowserLinks, useBrowserPane } from "./browserPane";
let feature = true;
vi.mock("./edition", () => ({ useEdition: () => ({ has: () => feature }) }));
const postMessage = vi.fn().mockResolvedValue({ ok: true });
const sessions = [{ key: "agent-a", label: "UI agent" }, { key: "agent-b", label: "QA agent" }] as SessionView[];
function View({ selected = sessions[0] }: { selected?: SessionView }) {
  useBrowserPane(sessions, selected);
  return <><BrowserPaneButton sessionKey={selected.key} />
    <section data-browser-session="agent-b"><a href="https://example.com/preview">QA preview</a></section>
    <a href="http://localhost:3000/">Dashboard preview</a>
    <a href="/files/read?path=README.md">File</a>
    <a href="https://example.com/export" download>Download</a></>;
}
beforeEach(() => {
  feature = true; postMessage.mockClear();
  window.__rubbertermDesktop = { currentTarget: "local", targets: [], canBrowseInApp: true };
  window.webkit = { messageHandlers: { browserPane: { postMessage } } };
});
afterEach(() => { cleanup(); delete window.__rubbertermDesktop; delete window.webkit; vi.restoreAllMocks(); });
it("routes by originating Focus/session pane and restores on agent selection", () => {
  const view = render(<View />);
  expect(postMessage).toHaveBeenCalledWith({ operation: "select", key: "agent-a", label: "UI agent" });
  expect(fireEvent.click(screen.getByText("QA preview"))).toBe(false);
  expect(postMessage).toHaveBeenLastCalledWith({ operation: "open", key: "agent-b", label: "QA agent", url: "https://example.com/preview" });
  fireEvent.click(screen.getByText("Dashboard preview"));
  expect(postMessage).toHaveBeenLastCalledWith({ operation: "open", key: "", label: "Dashboard", url: "http://localhost:3000/" });
  view.rerender(<View selected={sessions[1]} />);
  expect(postMessage).toHaveBeenLastCalledWith({ operation: "select", key: "agent-b", label: "QA agent" });
  fireEvent.click(screen.getByRole("button", { name: "Toggle browser pane" }));
  expect(postMessage).toHaveBeenLastCalledWith({ operation: "toggle", key: "agent-b", label: "QA agent" });
});
it("preserves modified clicks, file links and downloads", () => {
  render(<View />); postMessage.mockClear();
  for (const modifiers of [{ metaKey: true }, { ctrlKey: true }]) expect(fireEvent.click(screen.getByText("QA preview"), modifiers)).toBe(true);
  expect(fireEvent.click(screen.getByText("File"))).toBe(true);
  expect(fireEvent.click(screen.getByText("Download"))).toBe(true);
  expect(postMessage).not.toHaveBeenCalled();
});
it("stays absent in plain browsers and disables native browsing when flagged off", () => {
  delete window.__rubbertermDesktop;
  const plain = render(<View />);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("QA preview")); expect(postMessage).not.toHaveBeenCalled(); plain.unmount();
  window.__rubbertermDesktop = { currentTarget: "local", targets: [], canBrowseInApp: true };
  const native = render(<View />); postMessage.mockClear(); feature = false; native.rerender(<View />);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(postMessage).toHaveBeenCalledWith({ operation: "disable", key: "", label: "Dashboard" });
  postMessage.mockClear(); fireEvent.click(screen.getByText("QA preview")); expect(postMessage).not.toHaveBeenCalled();
});
it("rejects unsafe and malformed addresses", () => {
  for (const url of ["javascript:alert(1)", "file:///tmp/a", "data:text/html,x", "https://a:b@example.com", "http://", "https://example.com\n", "x".repeat(8193)]) expect(browserWebURL(url)).toBeNull();
  expect(browserWebURL("http://localhost:3000/a")?.host).toBe("localhost:3000");
});
it("shows the OSC 8 destination before opening in-app or with a modified click", () => {
  render(<View />); postMessage.mockClear();
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  const external = vi.spyOn(window, "open").mockReturnValue(null);
  const handler = terminalBrowserLinkHandler("agent-b");
  const range = { start: { x: 1, y: 1 }, end: { x: 12, y: 1 } };
  const target = "https://untrusted.example/actual-target";
  for (const modifiers of [{}, { metaKey: true }, { ctrlKey: true }]) {
    handler.activate(new MouseEvent("click", modifiers), target, range);
  }
  expect(confirm).toHaveBeenCalledTimes(3);
  expect(confirm).toHaveBeenLastCalledWith(`Do you want to navigate to ${target}?\n\nWARNING: This link could potentially be dangerous`);
  expect(postMessage).not.toHaveBeenCalled(); expect(external).not.toHaveBeenCalled();
  confirm.mockReturnValue(true);
  handler.activate(new MouseEvent("click"), target, range);
  expect(postMessage).toHaveBeenCalledWith({ operation: "open", key: "agent-b", label: "QA agent", url: target });
  handler.activate(new MouseEvent("click", { metaKey: true }), target, range);
  expect(external).toHaveBeenCalledWith(target, "_blank", "noopener,noreferrer");
});
it("maps wrapped terminal URLs to cells and keeps their source agent", () => {
  render(<View />);
  const rows = ["> http://localho", "st:3000/path.   "];
  const term = { buffer: { active: { getLine: (row: number) => rows[row] === undefined ? undefined : {
    isWrapped: row === 1, length: rows[row].length,
    getCell: (col: number) => ({ getWidth: () => 1, getChars: () => rows[row][col] }),
  } } } } as unknown as Terminal;
  const links = terminalBrowserLinks(term, 2, "agent-b");
  expect(links).toHaveLength(1); expect(links[0].text).toBe("http://localhost:3000/path");
  expect(links[0].range).toEqual({ start: { x: 3, y: 1 }, end: { x: 12, y: 2 } });
  links[0].activate(new MouseEvent("click"), links[0].text);
  expect(postMessage).toHaveBeenLastCalledWith({ operation: "open", key: "agent-b", label: "QA agent", url: "http://localhost:3000/path" });
  const external = vi.spyOn(window, "open").mockReturnValue(null);
  links[0].activate(new MouseEvent("click", { metaKey: true }), links[0].text);
  expect(external).toHaveBeenCalledWith("http://localhost:3000/path", "_blank", "noopener,noreferrer");
});
