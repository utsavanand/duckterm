import type { ReactNode } from "react";
import "./actionMenu.css";

const paths = {
  restart: <><path d="M20 7a8 8 0 1 0 0 10M20 3v5h-5"/></>,
  harness: <><path d="m8 4-4 4 4 4m8 0 4 4-4 4M4 8h11M9 16h11"/></>,
  model: <><rect x="6" y="6" width="12" height="12"/><path d="M9 2v4m6-4v4M9 18v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4"/></>,
  checkpoint: <><path d="M5 3h11l4 4v14H4V3h1M8 3v6h8V3M8 21v-8h8v8"/></>,
  fork: <><circle cx="6" cy="5" r="2"/><circle cx="18" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><path d="M6 7v10m12-10v2c0 4-12 3-12 7"/></>,
  merge: <><circle cx="6" cy="4" r="2"/><circle cx="18" cy="20" r="2"/><path d="M6 6v3c0 5 12 2 12 9M18 4v14m-4-10 4-4 4 4"/></>,
  float: <><rect x="7" y="3" width="14" height="13"/><path d="M7 7h14M3 8v13h14v-2"/></>,
  rename: <><path d="m4 16 12-12 4 4L8 20H4v-4m10-10 4 4"/></>,
  notes: <><path d="M5 3h10l4 4v14H5V3m10 0v5h4M8 12h8m-8 4h6"/></>,
  folder: <><path d="M3 6h7l2 3h9v11H3V6m8 7 3 3-3 3m-4-3h7"/></>,
  ungroup: <><path d="M3 6h7l2 3h9v11H3V6m5 8h8"/></>,
  clock: <><circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/></>,
  stop: <><rect x="5" y="5" width="14" height="14"/></>,
  archive: <><path d="M4 8v13h16V8M3 3h18v5H3zM9 12h6"/></>,
  check: <><path d="m5 12 4 4L19 6"/></>,
  chevron: <><path d="m9 5 7 7-7 7"/></>,
  terminal: <><path d="m4 5 6 7-6 7m9 0h7"/></>,
  grid: <><path d="M3 3h18v18H3V3m9 0v18M3 12h18"/></>,
  delete: <><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/></>,
  appearance: <><rect x="4" y="4" width="16" height="16"/><path d="M4 20 20 4M8 20 20 8"/></>,
  inbox: <><path d="m5 4-3 12v4h20v-4L19 4H5M2 16h6l2 3h4l2-3h6"/></>,
  resume: <><path d="m8 4 12 8-12 8V4Z"/></>,
  remote: <><rect x="3" y="3" width="18" height="13"/><path d="M8 21h8m-4-5v5"/></>,
  up: <><path d="m5 11 7-7 7 7M12 4v16"/></>,
};
export type ActionMenuIconName = keyof typeof paths;

export function ActionMenuIcon({ name }: { name: ActionMenuIconName }) {
  return <svg className="rd-action-menu-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">{paths[name]}</svg>;
}

/** Shared presentation only: the owning button retains its action, role and state. */
export function ActionMenuContent({ icon, children, trailing }: { icon: ActionMenuIconName; children: ReactNode; trailing?: ReactNode }) {
  return <span className="rd-action-menu-content"><ActionMenuIcon name={icon} /><span className="rd-action-menu-label">{children}</span><span className="rd-action-menu-trailing">{trailing}</span></span>;
}
