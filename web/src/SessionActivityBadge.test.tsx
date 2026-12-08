import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SessionActivityBadge } from "./SessionActivityBadge";
import type { SessionView } from "./types";
afterEach(() => { cleanup(); vi.useRealTimers(); });
it("follows waiting, idle settling and offline state instead of guessing from pin colors", () => {
  vi.useFakeTimers(); vi.setSystemTime(100_000);
  const session = { key: "a", label: "a", state: "waiting" } as SessionView;
  const view = render(<SessionActivityBadge session={session} initials="A" />);
  expect(screen.getByRole("img", { name: "Waiting for your response" })).toHaveTextContent("!");
  view.rerender(<SessionActivityBadge session={{ ...session, state: "busy", idleSince: 100_000 }} />);
  expect(document.querySelector(".rd-activity-badge")).toHaveClass("st-busy");
  act(() => vi.advanceTimersByTime(31_000));
  expect(document.querySelector(".rd-activity-badge")).toHaveClass("st-idle");
  view.rerender(<SessionActivityBadge session={{ ...session, state: "busy", hostOffline: true }} />);
  expect(screen.getByRole("img", { name: "Status unavailable" })).toHaveTextContent("?");
});
