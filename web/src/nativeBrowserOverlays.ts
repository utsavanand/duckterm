// A native browser is above the dashboard's DOM, regardless of CSS z-index.
// Suspend its embedded view while HTML dialogs and menus need that space.
const overlays = 'dialog[open], [role="dialog"], [role="menu"], [role="tooltip"], .rd-header-popup, [data-native-browser-overlay]';

export function observeBrowserOverlays(onChange: (covered: boolean) => void) {
  let previous: boolean | undefined;
  let candidates = new Set<Element>();
  const refresh = () => {
    const elements = [...document.querySelectorAll<HTMLElement>(overlays)];
    candidates = new Set(elements);
    const covered = elements.some(element => {
      for (let node: HTMLElement | null = element; node; node = node.parentElement) {
        const style = getComputedStyle(node);
        if (node.hidden || style.display === "none" || style.visibility === "hidden") return false;
      }
      return true;
    });
    if (covered !== previous) { previous = covered; onChange(covered); }
  };
  const containsOverlay = (node: Node) => node instanceof Element && (node.matches(overlays) || node.querySelector(overlays) !== null);
  const observer = new MutationObserver(records => {
    // Ignore terminal output and ordinary text updates; they can be continuous.
    if (records.some(record => record.type === "attributes"
      ? containsOverlay(record.target) || candidates.has(record.target as Element)
      : [...record.addedNodes, ...record.removedNodes].some(containsOverlay))) refresh();
  });
  observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["open", "hidden", "role", "class", "style"] });
  refresh();
  return () => observer.disconnect();
}
