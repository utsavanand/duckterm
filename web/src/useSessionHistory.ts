import { useCallback, useState } from "react";
import { hiddenHost } from "./desktop";
import { splitSessionRef } from "./hostTransport";
import type { SessionView } from "./types";

// Window-local navigation only. It never resumes, restarts or modifies sessions.
export function useSessionHistory(sessions: SessionView[], selected: string | null, select: (key: string | null) => void) {
  const [visits, setVisits] = useState<string[]>([]);
  const available = (key: string) => sessions.some(s => s.key === key && !["archived", "merged"].includes(s.state))
    && !hiddenHost(splitSessionRef(key).host);
  const navigate = useCallback((key: string | null) => {
    if (key && selected && key !== selected) setVisits(previous => [...previous, selected].slice(-100));
    select(key);
  }, [selected, select]);
  let previousIndex = visits.length - 1;
  while (previousIndex >= 0 && (visits[previousIndex] === selected || !available(visits[previousIndex]))) previousIndex--;
  const previous = previousIndex < 0 ? null : sessions.find(s => s.key === visits[previousIndex]) ?? null;
  function back() {
    if (!previous) return null;
    setVisits(visits.slice(0, previousIndex));
    select(previous.key);
    return previous.key;
  }
  return { navigate, previous, back };
}
