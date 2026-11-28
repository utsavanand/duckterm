import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { GLASS_DEFAULTS, parseGlassEffect, useGlassEffect } from "./useGlassEffect";

afterEach(() => { localStorage.clear(); delete window.webkit; delete window.__rubbertermDesktop; });
it("defaults off and recovers malformed persisted values", () => {
  expect(parseGlassEffect("oops")).toEqual(GLASS_DEFAULTS);
  expect(parseGlassEffect('{"enabled":"yes","tint":900,"translucency":-20}')).toEqual({ enabled: false, tint: 18, translucency: 0 });
});
it("persists independently of light/dark and restores the ordinary theme", () => {
  const { result, rerender } = renderHook(({ mode }) => useGlassEffect(mode), { initialProps: { mode: "dark" as "light" | "dark" } });
  act(() => result.current.setGlass({ enabled: true, tint: 18, translucency: 35 }));
  expect(document.documentElement.dataset.glass).toBe("true");
  expect(document.documentElement.dataset.nativeGlass).toBe("false");
  rerender({ mode: "light" });
  expect(result.current.glass.enabled).toBe(true);
  expect(JSON.parse(localStorage.getItem("rd-glass-effect")!).tint).toBe(18);
  act(() => result.current.setGlass({ ...result.current.glass, enabled: false }));
  expect(document.documentElement.dataset.glass).toBe("false");
});
it("honors native Reduce transparency changes and ignores stale bridge replies", async () => {
  window.__rubbertermDesktop = { currentTarget: "local", targets: [], canSetWindowAppearance: true };
  const postMessage = vi.fn().mockResolvedValue({ enabled: false, reduceTransparency: false });
  window.webkit = { messageHandlers: { windowAppearance: { postMessage } } };
  const { result } = renderHook(() => useGlassEffect("dark"));
  await waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
  let late: (value: { enabled: boolean; reduceTransparency: boolean }) => void = () => {};
  postMessage.mockImplementationOnce(() => new Promise(resolve => { late = resolve; }));
  act(() => result.current.setGlass({ ...result.current.glass, enabled: true }));
  postMessage.mockResolvedValue({ enabled: false, reduceTransparency: true });
  act(() => window.dispatchEvent(new Event("desktop-transparency-changed")));
  await waitFor(() => expect(result.current.reduced).toBe(true));
  await act(async () => late({ enabled: true, reduceTransparency: false }));
  expect(result.current.native).toBe(false);
  expect(document.documentElement.dataset.nativeGlass).toBe("false");
});

it("passes translucency changes to the native backing and keeps the approved tint", async () => {
  localStorage.setItem("rd-glass-effect", '{"enabled":true,"translucency":35,"tint":100}');
  window.__rubbertermDesktop = { currentTarget: "local", targets: [], canSetWindowAppearance: true };
  const postMessage = vi.fn().mockResolvedValue({ enabled: true, reduceTransparency: false });
  window.webkit = { messageHandlers: { windowAppearance: { postMessage } } };
  const { result } = renderHook(() => useGlassEffect("dark"));
  await waitFor(() => expect(result.current.native).toBe(true));
  expect(result.current.glass.tint).toBe(18);
  act(() => result.current.setGlass({ ...result.current.glass, translucency: 80 }));
  await waitFor(() => expect(postMessage).toHaveBeenLastCalledWith({ enabled: true, theme: "dark", translucency: 80 }));
  expect(document.documentElement.dataset.nativeGlass).toBe("true");
});
