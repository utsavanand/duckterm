import { expect, it } from "vitest";
import { evenColumns, leaves } from "./gridLayout";
import { initialDesks, parseDesks, updateDesks } from "./deskState";

const focus = () => ({ tree: evenColumns(["local", "~remote~6161~6262"], 1), docked: ["rest"] });
const initial = () => initialDesks(["local", "~remote~6161~6262", "rest"], focus());
it("imports existing Focus arrangement without changing its pins or shared layout", () => {
  const grid = focus(), before = structuredClone(grid), pins = ["local", "~remote~6161~6262", "rest"];
  const state = initialDesks(pins, grid);
  expect(state.desks[0].grid).toEqual(before);
  state.desks[0].grid.docked.push("new");
  expect(grid).toEqual(before);
  expect(pins).toEqual(["local", "~remote~6161~6262", "rest"]);
});
it("saves independent named desks and restores them including unloaded remote members", () => {
  const state = initial();
  let next = updateDesks(state, { type: "save-copy", source: "first-desk", id: "release", name: " Release " });
  next = updateDesks(next, { type: "members", id: "release", members: ["local"] });
  expect(next.desks[0]).toEqual(state.desks[0]);
  expect(next.desks[1].members).toEqual(["local"]);
  expect(leaves(next.desks[1].grid.tree!)).toEqual(["local"]);
  expect(parseDesks(JSON.stringify(next))).toEqual(next);
});
it("locked desks reject layout, membership and browser-column changes while allowing use", () => {
  let state = updateDesks(initial(), { type: "lock", id: "first-desk", locked: true });
  const locked = structuredClone(state.desks[0]);
  for (const action of [
    { type: "members", id: "first-desk", members: [] },
    { type: "layout", id: "first-desk", grid: { tree: null, docked: locked.members } },
    { type: "browser", id: "first-desk", visible: false, session: "local" },
  ] as const) state = updateDesks(state, action as Parameters<typeof updateDesks>[1]);
  expect(state.desks[0]).toEqual(locked);
  state = updateDesks(state, { type: "metrics", id: "first-desk", session: "local", visible: true });
  expect(state.desks[0].metrics).toEqual(["local"]);
  state = updateDesks(state, { type: "browser", id: "first-desk", visible: true, session: "rest" });
  expect(state.desks[0].browser.session).toBe("rest");
  state = updateDesks(state, { type: "needs-owner", session: "local" });
  expect(state.desks[0].metrics).toEqual([]);
});
it("rejects corrupt, duplicate and unsupported snapshots rather than dropping sessions", () => {
  const state = initial();
  for (const raw of ["{", "null", JSON.stringify({ ...state, version: 2 }),
    JSON.stringify({ ...state, active: "missing" }), JSON.stringify({ ...state, desks: [state.desks[0], state.desks[0]] }),
    JSON.stringify({ ...state, desks: [{ ...state.desks[0], grid: { tree: null, docked: [] } }] })]) expect(parseDesks(raw)).toBeNull();
});
it("rejects invalid names and unknown browser/metric references", () => {
  const state = initial();
  expect(updateDesks(state, { type: "rename", id: "first-desk", name: " " }).desks).toEqual(state.desks);
  expect(updateDesks(state, { type: "browser", id: "first-desk", visible: true, session: "other" }).desks).toEqual(state.desks);
  expect(updateDesks(state, { type: "metrics", id: "first-desk", session: "other", visible: true }).desks).toEqual(state.desks);
});
