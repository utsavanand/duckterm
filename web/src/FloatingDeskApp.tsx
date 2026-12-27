import { DesksView } from "./DesksView";
import { useDesks } from "./useDesks";
import { useEventStream } from "./useEventStream";
import { useTheme } from "./useTheme";
import { useGlassEffect } from "./useGlassEffect";
import { useInterfaceAppearance } from "./appearance";
import { useBrowserPane } from "./browserPane";
import { loadTermThemes, loadThemeOverrides, resolveTermTheme } from "./termThemes";
import { deskWindow } from "./deskWindows";
import { desktop } from "./desktop";
import { useToast } from "./ui";
import { useInboxCounts } from "./useInboxCounts";
import { useEdition } from "./edition";
export function FloatingDeskApp() {
  const { sessions } = useEventStream(), { resolved: mode } = useTheme(), { has } = useEdition();
  const { pending } = useInboxCounts(has("inbox"));
  useGlassEffect(mode); useInterfaceAppearance(); useBrowserPane(sessions, null);
  const controller = useDesks([], false), toast = useToast();
  return <DesksView controller={controller} sessions={sessions.map(s => ({ ...s, inboxPending: pending[s.key] ?? 0 }))}
    themeFor={s => resolveTermTheme(loadThemeOverrides(), loadTermThemes()[mode], mode, s.key, s.group)}
    onClose={() => void deskWindow("dock", desktop()!.floatingDesk!.id).catch(err => toast(err.message, "err"))} />;
}
