import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { NavigationIcon, NavigationIconName } from "./NavigationIcon";

/** Icon navigation retains names for assistive technology and keyboard users.
 * The label is portalled because the terminal pane clips overflow. */
export function SessionTab({ icon, count, selected, onClick }: {
  icon: NavigationIconName; count?: number; selected: boolean; onClick: () => void;
}) {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const tip = useRef<HTMLSpanElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const focused = useRef(false);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ left: 0, top: 0 });
  const label = count ? `${icon} (${count})` : icon;
  const cancel = () => clearTimeout(timer.current);
  const show = () => { cancel(); setOpen(true); };
  const leave = () => { cancel(); if (!focused.current) timer.current = setTimeout(() => setOpen(false), 120); };
  useEffect(() => () => clearTimeout(timer.current), []);
  useLayoutEffect(() => {
    if (!open || !button.current || !tip.current) return;
    const anchor = button.current.getBoundingClientRect(), bounds = tip.current.getBoundingClientRect();
    setPosition({
      left: Math.max(8, Math.min(window.innerWidth - bounds.width - 8, anchor.left + (anchor.width - bounds.width) / 2)),
      top: anchor.bottom + bounds.height + 8 < window.innerHeight ? anchor.bottom + 6 : Math.max(8, anchor.top - bounds.height - 6),
    });
  }, [open, label]);
  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    const key = (event: KeyboardEvent) => { if (event.key === "Escape") close(); };
    window.addEventListener("keydown", key);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => {
      window.removeEventListener("keydown", key);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [open]);
  return <>
    <button ref={button} className={`rd-session-tab${selected ? " active" : ""}`} aria-label={label} aria-pressed={selected}
      aria-describedby={open ? id : undefined} onPointerEnter={show} onPointerLeave={leave}
      onFocus={() => { focused.current = true; show(); }} onBlur={() => { focused.current = false; cancel(); setOpen(false); }}
      onClick={() => { cancel(); setOpen(false); onClick(); }}>
      <NavigationIcon name={icon} />
      {!!count && <span className="rd-session-tab-count" aria-hidden="true">{count}</span>}
    </button>
    {open && createPortal(<span ref={tip} id={id} role="tooltip" className="rd-session-tab-tooltip" style={position}
      onPointerEnter={cancel} onPointerLeave={leave}>{label}</span>, document.body)}
  </>;
}
