import { afterEach, expect, it, vi } from "vitest";
import { observeBrowserOverlays } from "./nativeBrowserOverlays";

afterEach(() => { document.body.replaceChildren(); });
const mutations = () => new Promise(resolve => setTimeout(resolve, 0));

it("tracks open/close and hidden ancestors without treating closed dialogs as overlays", async () => {
  const parent = document.createElement("section"), dialog = document.createElement("dialog");
  parent.append(dialog); document.body.append(parent);
  const change = vi.fn(), stop = observeBrowserOverlays(change);
  try {
    expect(change).toHaveBeenLastCalledWith(false);
    dialog.setAttribute("open", ""); await mutations();
    expect(change).toHaveBeenLastCalledWith(true);
    parent.hidden = true; await mutations();
    expect(change).toHaveBeenLastCalledWith(false);
    parent.hidden = false; await mutations();
    expect(change).toHaveBeenLastCalledWith(true);
    dialog.removeAttribute("open"); await mutations();
    expect(change).toHaveBeenLastCalledWith(false);
    expect(change).toHaveBeenCalledTimes(5);
  } finally { stop(); }
});

it("ignores terminal mutations and disconnects without further native messages", async () => {
  const term = document.createElement("div"); term.className = "xterm-rows"; document.body.append(term);
  const change = vi.fn(), stop = observeBrowserOverlays(change);
  for (let i = 0; i < 10; i++) {
    term.innerHTML = `<span style="color: red">output ${i}</span>`;
    await mutations();
  }
  expect(change.mock.calls).toEqual([[false]]);
  stop();
  const menu = document.createElement("div"); menu.setAttribute("role", "menu"); document.body.append(menu);
  await mutations();
  expect(change.mock.calls).toEqual([[false]]);
});
