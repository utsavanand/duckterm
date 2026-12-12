import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MessageTurnStatus } from "./MessageTurnStatus";
import type { SessionView } from "./types";

afterEach(() => { cleanup(); vi.useRealTimers(); });
it("does not keep an optimistic spinner indefinitely when the backend never reports activity", () => {
  vi.useFakeTimers({ now: 50000 });
  const session = { key: "a", state: "idle", updatedAt: 40000 } as SessionView;
  const submitted = { key: "a", at: 50000, eventAt: 40000 };
  const view = render(<MessageTurnStatus session={session} submitted={submitted} />);
  expect(screen.getByRole("status", { name: "Starting" })).toBeTruthy();
  act(() => vi.advanceTimersByTime(16000));
  expect(screen.getByRole("status", { name: "Waiting for status" }).className).not.toContain("working");
  view.rerender(<MessageTurnStatus session={{ ...session, updatedAt: 65000 }} submitted={submitted} />);
  expect(screen.queryByRole("status")).toBeNull();
});
it("never substitutes session age for turn duration and settles Stop like the sidebar", () => {
  vi.useFakeTimers({ now: 50000 });
  const session = { key: "a", state: "busy", startedAt: 1000, updatedAt: 49000, lastEventType: "PreToolUse", lastTool: "Bash" } as SessionView;
  const view = render(<MessageTurnStatus session={session} />);
  expect(screen.getByRole("status", { name: "Working" }).textContent).toBe("Working· Bash");
  view.rerender(<MessageTurnStatus session={{ ...session, lastEventType: "Stop", idleSince: 50000 }} />);
  act(() => vi.advanceTimersByTime(31000));
  expect(screen.queryByRole("status")).toBeNull();
  view.rerender(<MessageTurnStatus session={session} active={false} />);
  expect(screen.queryByRole("status")).toBeNull();
});
