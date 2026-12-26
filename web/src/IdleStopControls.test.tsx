import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type PulseEvent } from "./api";
import { IdleStopResume, IdleStopToggle } from "./IdleStopControls";
import { FleetPulse } from "./FleetPulse";
import { edition, FULL } from "./test/editions";

vi.mock("./api", () => ({ api: { idleStop: vi.fn(), setIdleStop: vi.fn(), resumeIdleStop: vi.fn(), fleetPulse: vi.fn() } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });
const notice: PulseEvent = { kind: "idle_stop", at: 10, title: "Stopped after 30 minutes idle", name: "agends-md", session_key: "agent", notice_id: "notice", can_resume: true };

it("configures idle stopping inline, with no dialog and no optimistic success", async () => {
  vi.mocked(api.idleStop).mockResolvedValue({ enabled: false, minutes: 30 });
  vi.mocked(api.setIdleStop).mockRejectedValue(new Error("Settings unavailable"));
  render(<IdleStopToggle sessionKey="agent" />);
  const toggle = await screen.findByRole("menuitemcheckbox");
  await act(async () => {});
  expect(toggle).not.toBeChecked();
  await act(async () => { fireEvent.click(toggle); });
  expect(api.setIdleStop).toHaveBeenCalledWith("agent", true);
  expect(screen.getByRole("alert")).toHaveTextContent("Settings unavailable");
  expect(toggle).not.toBeChecked();
  vi.mocked(api.setIdleStop).mockResolvedValue({ enabled: true, minutes: 30 });
  await act(async () => { fireEvent.click(toggle); });
  expect(toggle).toBeChecked();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("opening Pulse doesn't resume; its explicit action resumes the recorded stop", async () => {
  vi.mocked(api.fleetPulse).mockResolvedValue({ events: [notice] });
  vi.mocked(api.resumeIdleStop).mockResolvedValue({ resumed: true });
  const open = vi.fn();
  render(<FleetPulse needs={[]} now={100} onNeeds={vi.fn()} onOpenTerminal={open} />, { wrapper: edition(FULL) });
  const resume = await screen.findByRole("button", { name: "Resume" });
  expect(api.resumeIdleStop).not.toHaveBeenCalled();
  expect(screen.getByText("stopped after 30 minutes idle", { exact: false })).toBeVisible();
  await act(async () => { fireEvent.click(resume); });
  expect(api.resumeIdleStop).toHaveBeenCalledExactlyOnceWith("agent", "notice");
  expect(open).toHaveBeenCalledWith("agent");
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
});

it("keeps failed Resume visible without opening a terminal, and hides stale actions", async () => {
  const open = vi.fn();
  vi.mocked(api.resumeIdleStop).mockRejectedValue(new Error("This update is no longer current"));
  const view = render(<IdleStopResume event={notice} onResumed={open} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Resume" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("no longer current");
  expect(open).not.toHaveBeenCalled();
  view.rerender(<IdleStopResume event={{ ...notice, can_resume: false }} onResumed={open} />);
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
});


it("hides idle-stop Pulse records and filter in an edition without idle stopping", async () => {
  vi.mocked(api.fleetPulse).mockResolvedValue({ events: [notice] });
  render(<FleetPulse needs={[]} now={100} onNeeds={vi.fn()} onOpenTerminal={vi.fn()} />, { wrapper: edition(FULL.filter(f => f !== "idle_stopping")) });
  await act(async () => {});
  expect(screen.queryByRole("button", { name: "Idle stops" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
  expect(api.resumeIdleStop).not.toHaveBeenCalled();
});
