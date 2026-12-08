const paths = {
  "Terminal": <> <path d="m5 6 5 6-5 6M13 18h6"/> </>,
  "Messages": <> <path d="M20 11a8 8 0 0 1-8 8H5l-3 3V11a9 9 0 0 1 18 0Z"/><path d="M7 9h8M7 13h5"/> </>,
  "Timeline": <> <circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/> </>,
  "Inbox": <> <path d="M4 5h16l2 10v5H2v-5L4 5Z"/><path d="M2 15h6l2 3h4l2-3h6"/> </>,
  "Code explorer": <> <path d="M3 6h7l2 2h9v12H3Z"/><path d="m10 11-3 3 3 3m4-6 3 3-3 3"/> </>,
  "Artifacts": <> <path d="M6 3h8l4 4v14H6Z"/><path d="M14 3v5h4M9 12h6M9 16h4"/> </>,
  "PRs": <> <circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="19" r="2"/><path d="M6 7v10m6-12h2a4 4 0 0 1 4 4v8m-3-15-3 3 3 3"/> </>,
  "Flows": <> <rect x="3" y="3" width="6" height="6"/><rect x="15" y="15" width="6" height="6"/><path d="M9 6h5a4 4 0 0 1 4 4v5M6 9v9h9"/> </>,
  "Attention": <> <path d="m12 3 10 18H2L12 3Z"/><path d="M12 9v5m0 3v1"/> </>,
  "Spend": <> <path d="M4 20V10m5 10V5m5 15v-7m5 7V2"/> </>,
  "Pulse": <> <path d="M2 12h5l3-8 4 16 3-8h5"/> </>,
};
export type NavigationIconName = keyof typeof paths;
export function NavigationIcon({ name }: { name: NavigationIconName }) {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">{paths[name]}</svg>;
}
