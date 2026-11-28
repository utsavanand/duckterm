import { useCallback, useState } from "react";
import { hiddenHost } from "./desktop";
import { splitSessionRef } from "./hostTransport";
import type { SessionView } from "./types";

// Window-local navigation only. It never resumes, restarts or modifies sessions.
export function useSessionHistory(sessions: SessionView[], selected: string | null, select: (key: string | null) => void) {
  const [history, setHistory] = useState<{ past: string[]; future: string[] }>({ past: [], future: [] });
  const available = (key: string) => sessions.some(s => s.key === key && !["archived", "merged"].includes(s.state))
    && !hiddenHost(splitSessionRef(key).host);
  const navigate = useCallback((key: string | null) => {
    if (key && key !== selected) setHistory(previous => ({
      past: selected ? [...previous.past, selected].slice(-100) : previous.past,
      future: [],
    }));
    select(key);
  }, [selected, select]);
  function destination(visits: string[]) {
    let index = visits.length - 1;
    while (index >= 0 && (visits[index] === selected || !available(visits[index]))) index--;
    return { index, session: index < 0 ? null : sessions.find(s => s.key === visits[index]) ?? null };
  }
  const previous = destination(history.past), next = destination(history.future);
  function travel(direction: "past" | "future") {
    const target = direction === "past" ? previous : next;
    if (!target.session) return null;
    const opposite = direction === "past" ? "future" : "past";
    setHistory(current => ({ ...current,
      [direction]: current[direction].slice(0, target.index),
      [opposite]: selected ? [...current[opposite], selected].slice(-100) : current[opposite],
    }));
    select(target.session.key);
    return target.session.key;
  }
  return { navigate, previous: previous.session, next: next.session, back: () => travel("past"), forward: () => travel("future") };
}
