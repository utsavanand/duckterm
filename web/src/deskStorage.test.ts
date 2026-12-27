import { describe, expect, it } from "vitest";
import { initialDesks, updateDesks } from "./deskState";
import { DESKS_STORAGE_KEY, readDesks, writeDesks } from "./deskStorage";

function memory(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return { values, getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); } };
}
const first = () => initialDesks(["agent"], { tree: { type: "leaf", key: "agent" }, docked: [] });

describe("saved Desk persistence", () => {
  it("initializes without changing existing Focus or pins", () => {
    const store = memory({ "rd.grid.focus.v2": "existing", pins: "existing" });
    const before = readDesks(store);
    expect(before.kind).toBe("empty");
    expect(writeDesks(store, before, first()).kind).toBe("saved");
    expect(store.values.get("rd.grid.focus.v2")).toBe("existing");
    expect(store.values.get("pins")).toBe("existing");
    expect(readDesks(store).kind).toBe("ready");
  });
  it("preserves malformed or newer-format saved data instead of replacing it", () => {
    for (const raw of ["{partial", '{"version":2}']) {
      const store = memory({ [DESKS_STORAGE_KEY]: raw });
      expect(writeDesks(store, readDesks(store), first()).kind).toBe("blocked");
      expect(store.values.get(DESKS_STORAGE_KEY)).toBe(raw);
    }
  });
  it("does not silently overwrite an intervening edit", () => {
    const state = first(), store = memory({ [DESKS_STORAGE_KEY]: JSON.stringify(state) });
    const old = readDesks(store);
    const next = updateDesks(state, { type: "rename", id: state.active, name: "Other edit" });
    store.setItem(DESKS_STORAGE_KEY, JSON.stringify(next));
    const result = writeDesks(store, old, state);
    expect(result.kind).toBe("changed");
    expect(store.values.get(DESKS_STORAGE_KEY)).toBe(JSON.stringify(next));
  });
  it("reports unavailable storage without pretending a save succeeded", () => {
    const store = memory(), before = readDesks(store);
    expect(writeDesks({ ...store, setItem: () => { throw new Error("quota"); } }, before, first()).kind).toBe("unavailable");
    expect(readDesks({ ...store, getItem: () => { throw new Error("denied"); } }).kind).toBe("unreadable");
    expect(store.values.size).toBe(0);
  });
  it("returns a snapshot independent from subsequent caller mutations", () => {
    const store = memory(), state = first();
    const result = writeDesks(store, readDesks(store), state);
    state.desks[0].name = "unsaved";
    expect(result.kind === "saved" && result.snapshot.state.desks[0].name).toBe("My desk");
  });
});
