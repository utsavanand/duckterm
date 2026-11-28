import { act, cleanup, renderHook } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it } from "vitest";
import { useSessionHistory } from "./useSessionHistory";
import { sessionRef } from "./hostTransport";
import { allowRemoteWorkspaces } from "./desktop";
import type { SessionView } from "./types";
const row = (key: string) => ({ key, label: key, state: "idle" } as SessionView);
afterEach(() => { cleanup(); allowRemoteWorkspaces(null); });
function mount(rows: SessionView[]) {
  return renderHook(({ sessions }) => {
    const [key, select] = useState<string | null>(rows[0].key);
    return { key, select, ...useSessionHistory(sessions, key, select) };
  }, { initialProps: { sessions: rows } });
}
it("walks visits backwards without recording Back as a fresh visit or duplicating same-session clicks", () => {
  const view = mount([row("a"), row("b"), row("c")]);
  act(() => view.result.current.navigate("b"));
  act(() => view.result.current.navigate("b"));
  act(() => view.result.current.navigate("c"));
  expect(view.result.current.previous?.key).toBe("b");
  act(() => view.result.current.back());
  expect(view.result.current.key).toBe("b");
  expect(view.result.current.previous?.key).toBe("a");
  act(() => view.result.current.back());
  expect(view.result.current.key).toBe("a");
  expect(view.result.current.previous).toBeNull();
});
it("skips removed and archived visits while distinguishing identical session IDs on different hosts", () => {
  allowRemoteWorkspaces(true);
  const remote = sessionRef("cloud", "a"), rows = [row("a"), row(remote), row("c"), row("d")];
  const view = mount(rows);
  act(() => view.result.current.navigate(remote));
  act(() => view.result.current.navigate("c"));
  act(() => view.result.current.navigate("d"));
  view.rerender({ sessions: [rows[0], rows[1], rows[3]] });
  expect(view.result.current.previous?.key).toBe(remote);
  act(() => view.result.current.back());
  expect(view.result.current.key).toBe(remote);
  expect(view.result.current.previous?.key).toBe("a");
  view.rerender({ sessions: [{ ...rows[0], state: "archived" }, rows[1], rows[3]] });
  expect(view.result.current.previous).toBeNull();
});
it("does not add automatic selection restoration or fallback to the visit stack", () => {
  const view = mount([row("a"), row("b")]);
  act(() => view.result.current.select("b"));
  expect(view.result.current.previous).toBeNull();
});
it("restores forward visits and clears that path only when a different session is opened", () => {
  const view = mount([row("a"), row("b"), row("c"), row("d")]);
  act(() => view.result.current.navigate("b"));
  act(() => view.result.current.navigate("c"));
  act(() => view.result.current.back());
  expect(view.result.current.next?.key).toBe("c");
  act(() => view.result.current.navigate("b"));
  expect(view.result.current.next?.key).toBe("c");
  act(() => view.result.current.back());
  act(() => view.result.current.forward());
  expect(view.result.current.key).toBe("b");
  act(() => view.result.current.forward());
  expect(view.result.current.key).toBe("c");
  expect(view.result.current.next).toBeNull();
  act(() => view.result.current.back());
  act(() => view.result.current.navigate("d"));
  expect(view.result.current.next).toBeNull();
  expect(view.result.current.previous?.key).toBe("b");
});
it("skips removed forward visits", () => {
  const rows = [row("a"), row("b"), row("c")], view = mount(rows);
  act(() => view.result.current.navigate("b"));
  act(() => view.result.current.navigate("c"));
  act(() => view.result.current.back());
  act(() => view.result.current.back());
  view.rerender({ sessions: [rows[0], rows[2]] });
  expect(view.result.current.next?.key).toBe("c");
  act(() => view.result.current.forward());
  expect(view.result.current.key).toBe("c");
});
