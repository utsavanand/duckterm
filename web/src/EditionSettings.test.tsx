import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { EditionSettings } from "./EditionSettings";
import { StaticEdition } from "./edition";
import { HeaderMenus } from "./HeaderMenus";
import { api } from "./api";

vi.mock("./api", () => ({ api: { updateSubscription: vi.fn(), setUpdateSubscription: vi.fn() } }));
vi.mock("./UpdateDuckTerm", () => ({ UpdateDuckTerm: () => null }));
const bridge = vi.fn();
beforeEach(() => {
  window.__rubbertermDesktop = { currentTarget: "local", canSwitchEdition: true, targets: [] };
  window.webkit = { messageHandlers: { editionSwitch: { postMessage: bridge } } };
  vi.mocked(api.updateSubscription).mockResolvedValue({ state: "none" });
  bridge.mockResolvedValue({ id: "full", confirmed: true });
});
afterEach(() => { cleanup(); vi.resetAllMocks(); delete window.__rubbertermDesktop; delete window.webkit; });
const mount = (id: "code" | "full" = "code") => render(<StaticEdition id={id} features={["edition_switch"]}><EditionSettings onClose={vi.fn()} /></StaticEdition>);

it("enables without an email and sends nothing without explicit Subscribe", async () => {
  mount();
  const checkbox = await screen.findByRole("checkbox", { name: "Email me DuckTerm updates" });
  expect(checkbox).not.toBeChecked();
  expect(screen.getByRole("link", { name: "Privacy" })).toHaveAttribute("href", "https://duckteams.utsava.dev/download-privacy");
  fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
  expect(await screen.findByText("DuckWorks is turned on for this workspace.")).toBeInTheDocument();
  expect(bridge).toHaveBeenCalledWith({ id: "full" });
  expect(api.setUpdateSubscription).not.toHaveBeenCalled();
});

it("keeps an explicit opt-in draft across an edition switch", async () => {
  mount();
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.change(screen.getByRole("textbox", { name: "Email address" }), { target: { value: "fixture@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
  await screen.findByText("DuckWorks is turned on for this workspace.");
  expect(screen.getByRole("textbox", { name: "Email address" })).toHaveValue("fixture@example.test");
  expect(api.setUpdateSubscription).not.toHaveBeenCalled();
});

it("does not turn a missing confirmation into success", async () => {
  bridge.mockResolvedValue({ id: "full", confirmed: false });
  mount();
  fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("not confirmed");
  expect(screen.getByRole("button", { name: "Turn on" })).toBeEnabled();
});

it("confirms downgrade before calling native", async () => {
  bridge.mockResolvedValue({ id: "code", confirmed: true });
  mount("full");
  fireEvent.click(screen.getByRole("button", { name: "Back to DuckTeams" }));
  expect(bridge).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Keep DuckWorks" }));
  expect(bridge).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Back to DuckTeams" }));
  fireEvent.click(screen.getByRole("button", { name: "Back to DuckTeams" }));
  await screen.findByRole("button", { name: "Turn on" });
  expect(bridge).toHaveBeenCalledOnce();
});

it("shows unconfirmed unsubscribe and leaves edition usable", async () => {
  vi.mocked(api.updateSubscription).mockResolvedValue({ state: "pending", email: "fixture@example.test", subscribe: false });
  mount();
  expect(await screen.findByText(/Unsubscribe pending/)).toHaveTextContent("may still receive");
  expect(screen.getByRole("button", { name: "Turn on" })).toBeEnabled();
  expect(screen.queryByText(/Subscribed to/)).not.toBeInTheDocument();
});

it("offers a retry after exhaustion without claiming unsubscribe succeeded", async () => {
  vi.mocked(api.updateSubscription).mockResolvedValue({ state: "failed", email: "fixture@example.test", subscribe: false });
  vi.mocked(api.setUpdateSubscription).mockResolvedValue({ state: "pending", email: "fixture@example.test", subscribe: false });
  mount("full");
  fireEvent.click(await screen.findByRole("button", { name: "Retry request" }));
  await waitFor(() => expect(api.setUpdateSubscription).toHaveBeenCalledWith("fixture@example.test", false));
});

it("requires an explicit Subscribe click and preserves pending state", async () => {
  let resolve!: (value: {state: "pending"; email: string; subscribe: boolean}) => void;
  vi.mocked(api.setUpdateSubscription).mockReturnValue(new Promise(r => { resolve = r; }));
  mount();
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "fixture@example.test" } });
  expect(api.setUpdateSubscription).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Subscribe" }));
  expect(screen.getByRole("button", { name: "Turn on" })).toBeEnabled();
  vi.mocked(api.updateSubscription).mockResolvedValue({ state: "pending", email: "fixture@example.test", subscribe: true });
  await act(async () => resolve({ state: "pending", email: "fixture@example.test", subscribe: true }));
  expect(await screen.findByText(/Subscription pending/)).toBeInTheDocument();
});

it.each([false, true])("hides the entry unless enabled: %s", async enabled => {
  render(<StaticEdition id="code" features={enabled ? ["edition_switch"] : []}><HeaderMenus density="standard" onDensity={vi.fn()} notifyOn={false} onNotify={vi.fn()} onAction={vi.fn()} /></StaticEdition>);
  fireEvent.click(screen.getByRole("button", { name: /Settings/ }));
  expect(screen.queryByRole("button", { name: /Get DuckWorks/ }) !== null).toBe(enabled);
});

it("lets a rejected email be corrected with an explicit new submission", async () => {
  vi.mocked(api.updateSubscription).mockResolvedValue({ state: "failed", email: "wrong@example.test", subscribe: true, reason: "invalid" });
  vi.mocked(api.setUpdateSubscription).mockResolvedValue({ state: "pending", email: "correct@example.test", subscribe: true });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Edit email" }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "correct@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Subscribe" }));
  await waitFor(() => expect(api.setUpdateSubscription).toHaveBeenCalledWith("correct@example.test", true));
});
