import { leaves } from "./gridLayout";
import { isSavedGrid, reconcileGrid, type SavedGrid } from "./gridStorage";

// Desk state contains layout and session references only. Session pins, agent
// processes and browser sign-ins remain owned by their existing services.
export interface Desk {
  id: string;
  name: string;
  members: string[];
  grid: SavedGrid;
  locked: boolean;
  browser: { visible: boolean; session: string | null };
  metrics: string[];
}
export interface DeskState { version: 1; active: string; desks: Desk[] }
const LIMIT = 32;
const validName = (name: string) => name.trim().length > 0 && name.trim().length <= 80;
const unique = (values: string[]) => new Set(values).size === values.length;
const keys = (value: unknown): value is string[] => Array.isArray(value) && value.length <= 500 &&
  value.every(key => typeof key === "string" && key.length > 0 && key.length <= 1024) && unique(value);

export function validDesk(value: unknown): value is Desk {
  if (!value || typeof value !== "object") return false;
  const desk = value as Desk;
  if (typeof desk.id !== "string" || !/^[a-zA-Z0-9_-]{1,80}$/.test(desk.id) ||
    typeof desk.name !== "string" || !validName(desk.name) || !keys(desk.members) ||
    !isSavedGrid(desk.grid) || typeof desk.locked !== "boolean" || !keys(desk.metrics) ||
    !desk.browser || typeof desk.browser.visible !== "boolean" ||
    !(desk.browser.session === null || desk.members.includes(desk.browser.session))) return false;
  const placed = [...(desk.grid.tree ? leaves(desk.grid.tree) : []), ...desk.grid.docked];
  return unique(placed) && placed.length === desk.members.length && placed.every(key => desk.members.includes(key)) &&
    desk.metrics.every(key => desk.members.includes(key));
}

/** Call once after pins and their existing Focus layout have loaded. No writes
 * to the legacy layout or pins; missing remote sessions retain their place. */
export function initialDesks(pins: string[], focus: SavedGrid): DeskState {
  const members = [...new Set(pins)];
  const desk: Desk = { id: "first-desk", name: "My desk", members,
    grid: reconcileGrid(structuredClone(focus), members, 3), locked: false,
    browser: { visible: true, session: members[0] ?? null }, metrics: [] };
  if (!validDesk(desk)) throw new Error("Invalid Focus layout");
  return { version: 1, active: desk.id, desks: [desk] };
}

/** An unreadable snapshot is not an instruction to replace it or drop agents. */
export function parseDesks(raw: string): DeskState | null {
  if (raw.length > 1_000_000) return null;
  try {
    const state = JSON.parse(raw);
    if (state?.version !== 1 || !Array.isArray(state.desks) || !state.desks.length || state.desks.length > LIMIT ||
      !state.desks.every(validDesk) || !unique(state.desks.map((desk: Desk) => desk.id)) ||
      !state.desks.some((desk: Desk) => desk.id === state.active)) return null;
    return state;
  } catch { return null; }
}

export type DeskAction =
  | { type: "select"; id: string }
  | { type: "save-copy"; source: string; id: string; name: string }
  | { type: "rename"; id: string; name: string }
  | { type: "lock"; id: string; locked: boolean }
  | { type: "layout"; id: string; grid: SavedGrid }
  | { type: "members"; id: string; members: string[] }
  | { type: "browser"; id: string; visible: boolean; session: string | null }
  | { type: "metrics"; id: string; session: string; visible: boolean }
  | { type: "needs-owner"; session: string };

export function updateDesks(state: DeskState, action: DeskAction): DeskState {
  if (action.type === "select") return state.desks.some(desk => desk.id === action.id) ? { ...state, active: action.id } : state;
  if (action.type === "save-copy") {
    const source = state.desks.find(desk => desk.id === action.source);
    if (!source || state.desks.length >= LIMIT || state.desks.some(desk => desk.id === action.id)) return state;
    const copy = { ...structuredClone(source), id: action.id, name: action.name.trim() };
    return validDesk(copy) ? { ...state, active: copy.id, desks: [...state.desks, copy] } : state;
  }
  if (action.type === "needs-owner") {
    return { ...state, desks: state.desks.map(desk => desk.metrics.includes(action.session)
      ? { ...desk, metrics: desk.metrics.filter(key => key !== action.session) } : desk) };
  }
  return { ...state, desks: state.desks.map(desk => {
    if (desk.id !== action.id) return desk;
    let next = desk;
    switch (action.type) {
      case "rename": next = { ...desk, name: action.name.trim() }; break;
      case "lock": next = { ...desk, locked: action.locked }; break;
      case "layout": if (!desk.locked) next = { ...desk, grid: structuredClone(action.grid) }; break;
      case "members": {
        if (desk.locked || !keys(action.members)) break;
        next = { ...desk, members: [...action.members], grid: reconcileGrid(desk.grid, action.members, 3),
          metrics: desk.metrics.filter(key => action.members.includes(key)),
          browser: { ...desk.browser, session: action.members.includes(desk.browser.session ?? "") ? desk.browser.session : action.members[0] ?? null } };
        break;
      }
      case "browser":
        if (!desk.locked || action.visible === desk.browser.visible) next = { ...desk, browser: { visible: action.visible, session: action.session } };
        break;
      case "metrics":
        if (desk.members.includes(action.session)) next = { ...desk, metrics: action.visible
          ? [...new Set([...desk.metrics, action.session])] : desk.metrics.filter(key => key !== action.session) };
        break;
    }
    return validDesk(next) ? next : desk;
  }) };
}
