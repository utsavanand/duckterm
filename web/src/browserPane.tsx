import { useEffect } from "react";
import type { Terminal as Xterm, ILink, ILinkHandler } from "@xterm/xterm";
import type { SessionView } from "./types";
import { desktop } from "./desktop";
import { useEdition } from "./edition";
import { useToast } from "./ui";

let enabled = false;
let names = new Map<string, string>();
export const canBrowseInApp = () => desktop()?.canBrowseInApp === true && !!window.webkit?.messageHandlers?.browserPane;
export function browserWebURL(raw: string): URL | null {
  try {
    const value = new URL(raw);
    return raw.length <= 8192 && !Array.from(raw).some(c => c.charCodeAt(0) < 32 || c.charCodeAt(0) === 127) && ["https:", "http:"].includes(value.protocol) && !value.username && !value.password ? value : null;
  } catch { return null; }
}
export async function browserPaneRequest(operation: "open" | "select" | "toggle" | "clear" | "disable", key = "", url?: string) {
  const bridge = window.webkit?.messageHandlers?.browserPane;
  if (!canBrowseInApp() || !bridge) throw new Error("Browser pane is available in the Mac app.");
  return bridge.postMessage({ operation, key, label: names.get(key) ?? (key ? key.slice(0, 128) : "Dashboard"), ...(url ? { url } : {}) });
}
export function openBrowserURL(raw: string, key: string, external = false): boolean {
  const url = browserWebURL(raw);
  if (!url || !enabled || !canBrowseInApp() || external) return false;
  void browserPaneRequest("open", key, url.href).catch(() => window.open(url.href, "_blank", "noopener,noreferrer"));
  return true;
}
/** OSC 8 labels can hide their destination; retain xterm's warning in both routes. */
export function terminalBrowserLinkHandler(key: string): ILinkHandler {
  return { activate: (event, raw) => {
    if (!browserWebURL(raw) || !window.confirm(`Do you want to navigate to ${raw}?\n\nWARNING: This link could potentially be dangerous`)) return;
    if (!openBrowserURL(raw, key, event.metaKey || event.ctrlKey)) window.open(raw, "_blank", "noopener,noreferrer");
  } };
}
export function useBrowserPane(sessions: SessionView[], selected: SessionView | null) {
  const { has } = useEdition();
  const active = has("browser_pane") && canBrowseInApp();
  const toast = useToast();
  useEffect(() => { names = new Map(sessions.map(s => [s.key, Array.from(s.label).map(c => c.charCodeAt(0) < 32 || c.charCodeAt(0) === 127 ? " " : c).slice(0, 64).join("")])); }, [sessions]);
  useEffect(() => {
    enabled = active;
    if (!active && canBrowseInApp()) void browserPaneRequest("disable").catch(() => undefined);
    const click = (event: MouseEvent) => {
      if (!active || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      const anchor = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>("a[href]") : null;
      if (!anchor || anchor.hasAttribute("download") || !/^https?:\/\//i.test(anchor.getAttribute("href") ?? "")) return;
      const source = anchor.closest<HTMLElement>("[data-browser-session]")?.dataset.browserSession ?? "";
      if (openBrowserURL(anchor.href, source)) { event.preventDefault(); event.stopPropagation(); }
    };
    document.addEventListener("click", click);
    return () => { enabled = false; document.removeEventListener("click", click); };
  }, [active]);
  useEffect(() => {
    if (active) void browserPaneRequest("select", selected?.key ?? "").catch(error => toast(String(error)));
  }, [active, selected?.key, toast]);
}
export function BrowserPaneButton({ sessionKey = "" }: { sessionKey?: string }) {
  const { has } = useEdition(); const toast = useToast();
  if (!has("browser_pane") || !canBrowseInApp()) return null;
  return <button type="button" className="rd-btn rd-btn-sm rd-btn-ghost" title="Browser (⌘⇧B)" aria-label="Toggle browser pane"
    onClick={() => void browserPaneRequest("toggle", sessionKey).catch(error => toast(String(error)))}>
    <svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><rect x="2" y="3" width="16" height="14" /><path d="M2 7h16" /></svg>
  </button>;
}

/** Map wrapped terminal text back to cell coordinates, including wide characters. */
export function terminalBrowserLinks(term: Xterm, lineNumber: number, key: string): ILink[] {
  if (!enabled) return [];
  const buffer = term.buffer.active;
  let first = lineNumber - 1;
  while (first > 0 && buffer.getLine(first)?.isWrapped && lineNumber - first < 32) first--;
  let text = "";
  const cells: { x: number; y: number }[] = [];
  for (let row = first; row < first + 32; row++) {
    const line = buffer.getLine(row); if (!line || (row > first && !line.isWrapped)) break;
    for (let col = 0; col < line.length; col++) {
      const cell = line.getCell(col); if (!cell || cell.getWidth() === 0) continue;
      const chars = cell.getChars() || " ";
      text += chars;
      for (let n = 0; n < chars.length; n++) cells.push({ x: col + 1, y: row + 1 });
    }
  }
  return Array.from(text.matchAll(/https?:\/\/[^\s<>"'`]+/g)).flatMap(match => {
    const raw = match[0].replace(/[),.;!?\]}]+$/, "");
    const start = cells[match.index!], end = cells[match.index! + raw.length - 1];
    if (!browserWebURL(raw) || !start || !end || lineNumber < start.y || lineNumber > end.y) return [];
    return [{ text: raw, range: { start, end }, activate: (event: MouseEvent) => {
      if (!openBrowserURL(raw, key, event.metaKey || event.ctrlKey)) window.open(raw, "_blank", "noopener,noreferrer");
    } }];
  });
}
