import { useEffect, useState } from "react";
import "./desktop";

export type GlassEffect = { enabled: boolean; translucency: number; tint: number };
export const GLASS_DEFAULTS: GlassEffect = { enabled: false, translucency: 35, tint: 18 };
const KEY = "rd-glass-effect";

export function parseGlassEffect(value: string | null): GlassEffect {
  try {
    const data = JSON.parse(value ?? "null");
    const number = (key: "translucency" | "tint", max: number) =>
      typeof data?.[key] === "number" && Number.isFinite(data[key])
        ? Math.max(0, Math.min(max, data[key])) : GLASS_DEFAULTS[key];
    return { enabled: data?.enabled === true, translucency: number("translucency", 80), tint: GLASS_DEFAULTS.tint };
  } catch { return { ...GLASS_DEFAULTS }; }
}

export function useGlassEffect(mode: "light" | "dark") {
  const [glass, setGlass] = useState<GlassEffect>(() => {
    try { return parseGlassEffect(localStorage.getItem(KEY)); } catch { return { ...GLASS_DEFAULTS }; }
  });
  const [native, setNative] = useState(false);
  const [reduced, setReduced] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const storage = (e: StorageEvent) => { if (e.key === KEY || e.key === null) setGlass(parseGlassEffect(e.newValue)); };
    const refresh = () => setRevision(n => n + 1);
    window.addEventListener("storage", storage);
    window.addEventListener("desktop-targets-changed", refresh);
    window.addEventListener("desktop-transparency-changed", refresh);
    return () => {
      window.removeEventListener("storage", storage);
      window.removeEventListener("desktop-targets-changed", refresh);
      window.removeEventListener("desktop-transparency-changed", refresh);
    };
  }, []);
  useEffect(() => {
    try { localStorage.setItem(KEY, JSON.stringify(glass)); } catch { /* Session-only if storage is unavailable. */ }
  }, [glass]);
  useEffect(() => {
    let current = true;
    const bridge = window.webkit?.messageHandlers?.windowAppearance;
    if (!window.__rubbertermDesktop?.canSetWindowAppearance || !bridge) {
      setNative(false); setReduced(false); return;
    }
    bridge.postMessage({ enabled: glass.enabled, theme: mode, translucency: glass.translucency }).then(result => {
      if (!current) return;
      setNative(result.enabled === true);
      setReduced(result.reduceTransparency === true);
    }).catch(() => { if (current) setNative(false); });
    return () => { current = false; };
  }, [glass.enabled, glass.translucency, mode, revision]);
  useEffect(() => {
    const root = document.documentElement;
    root.dataset.glass = String(glass.enabled);
    root.dataset.nativeGlass = String(glass.enabled && native && !reduced);
    const tint = (n: number) => Math.round(n * GLASS_DEFAULTS.tint / 100);
    const light = mode === "light";
    // The window frame carries the tint; reading surfaces stay near-neutral.
    root.style.setProperty("--glass-chrome-rgb", light ? `${239 - tint(5)}, ${239 + tint(4)}, ${239 - tint(2)}` : `${24 - tint(3)}, ${24 + tint(12)}, ${24 + tint(2)}`);
    root.style.setProperty("--glass-chrome-opacity", String(1 - glass.translucency * .009));
    root.style.setProperty("--glass-panel-opacity", String(1 - glass.translucency * .006));
    root.style.setProperty("--glass-reading-opacity", String(1 - glass.translucency * .0035));
    return () => { delete root.dataset.glass; delete root.dataset.nativeGlass; };
  }, [glass, mode, native, reduced]);
  return { glass, setGlass, native, reduced };
}
