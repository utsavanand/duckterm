import { useSyncExternalStore } from "react";
import { flushSync } from "react-dom";
import { desktop } from "./desktop";
import type { Desk } from "./deskState";
export interface FloatingDesk { id: string; members: string[] }
let floating: readonly FloatingDesk[] = window.__rubbertermDesktop?.floatingDesks ?? [];
const listeners = new Set<() => void>();
window.addEventListener("floating-desks-changed", event => {
  const next = (event as CustomEvent).detail?.desks;
  if (!Array.isArray(next) || !next.every(d => typeof d?.id === "string" && Array.isArray(d.members) && d.members.every((k: unknown) => typeof k === "string"))) return;
  flushSync(() => { floating = next; listeners.forEach(fn => fn()); });
});
export function useFloatingDesks() {
  return useSyncExternalStore(fn => { listeners.add(fn); return () => { listeners.delete(fn); }; }, () => floating);
}
export const canFloatDesks = () => !!desktop()?.canFloatDesks && !!window.webkit?.messageHandlers?.deskWindow;
export async function deskWindow(operation: "open" | "focus" | "dock" | "pin" | "restore" | "edit", id = "", detail: { members?: string[]; pinned?: boolean; desk?: Desk } = {}) {
  if (!canFloatDesks()) throw new Error("Desks need the current Mac app to open in separate windows.");
  return await window.webkit!.messageHandlers!.deskWindow!.postMessage({ operation, id, ...detail }) as { restore?: string[] };
}
