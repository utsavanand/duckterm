import { evenRow, LayoutNode, leaves, removeLeaf } from "./gridLayout";
export interface SavedGrid { tree: LayoutNode | null; docked: string[] }
export function addPane(node: LayoutNode | null, key: string): LayoutNode {
  return node ? { type: "split", dir: "row", children: [node, { type: "leaf", key }], weights: [Math.max(1, leaves(node).length), 1] } : evenRow([key]);
}
function validTree(value: unknown, seen: Set<string>, depth = 0): value is LayoutNode {
  if (!value || typeof value !== "object" || depth > 20 || seen.size > 500) return false;
  const n = value as Record<string, unknown>;
  if (n.type === "leaf") {
    if (typeof n.key !== "string" || !n.key || seen.has(n.key)) return false;
    seen.add(n.key); return true;
  }
  return n.type === "split" && (n.dir === "row" || n.dir === "col") &&
    Array.isArray(n.children) && n.children.length >= 2 && n.children.length <= 500 &&
    Array.isArray(n.weights) && n.weights.length === n.children.length &&
    n.weights.every(w => typeof w === "number" && Number.isFinite(w) && w > 0 && w < 1e6) &&
    n.children.every(c => validTree(c, seen, depth + 1));
}
export function isSavedGrid(value: unknown): value is SavedGrid {
  if (!value || typeof value !== "object") return false;
  const saved = value as Record<string, unknown>;
  return Array.isArray(saved.docked) && saved.docked.length <= 500 &&
    saved.docked.every((key: unknown) => typeof key === "string") &&
    (saved.tree === null || validTree(saved.tree, new Set()));
}
// Sessions new to a saved layout open as panes only while fewer than newPaneLimit
// are visible; the rest dock, so a long pin list never reopens every terminal.
export function reconcileGrid(saved: SavedGrid, keys: string[], newPaneLimit = Infinity): SavedGrid {
  const allowed = new Set(keys);
  let tree = saved.tree;
  for (const key of tree ? leaves(tree) : []) if (!allowed.has(key)) tree = tree ? removeLeaf(tree, key) : null;
  const visible = new Set(tree ? leaves(tree) : []);
  const docked = [...new Set(saved.docked)].filter(key => allowed.has(key) && !visible.has(key));
  const known = new Set([...visible, ...docked]);
  for (const key of keys) {
    if (known.has(key)) continue;
    known.add(key);
    if ((tree ? leaves(tree).length : 0) < newPaneLimit) tree = addPane(tree, key);
    else docked.push(key);
  }
  return { tree, docked };
}
export function loadGrid(storageKey: string | undefined, keys: string[], newPaneLimit = Infinity): SavedGrid {
  const fallback = { tree: keys.length ? evenRow(keys.slice(0, 3)) : null, docked: keys.slice(3) };
  if (!storageKey) return fallback;
  try {
    const raw = localStorage.getItem(storageKey);
    if (!raw || raw.length > 100_000) return fallback;
    const saved = JSON.parse(raw);
    if (!isSavedGrid(saved)) return fallback;
    return reconcileGrid(saved, keys, newPaneLimit);
  } catch { return fallback; }
}
export function saveGrid(storageKey: string | undefined, saved: SavedGrid) {
  if (!storageKey) return;
  try { localStorage.setItem(storageKey, JSON.stringify(saved)); } catch { /* Optional storage. */ }
}
