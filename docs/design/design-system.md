# Design system: Mono lab

The visual style of record for the DuckTerm web app. Owner decision, 2026-11-26. Lands at `docs/design/design-system.md` with the first token PR. Previews the owner approved: Home (artifact P5vBUrFJ…), PR review "1 Mono lab" (BCD8tsP3…).

## Where it lives

| What | Where | Rule |
|---|---|---|
| Tokens (colour, type, shape) | `web/src/theme.css`, `:root` | The only place a colour, font stack, radius or shadow value is written |
| Fonts | `web/src/fonts/` (Geist, Geist Mono variable woff2 + `Geist-OFL.txt`) | Bundled. No runtime font loading. The OFL text ships beside the files |
| `@font-face` | `theme.css` | Declared once. Shared by every page, including portalled dialogs |
| Page CSS | `web/src/*.css` | Consumes tokens through `var()`. No hex, rgb(), radius or shadow literals |

A page that needs a value the tokens don't have adds a token in `theme.css`. It doesn't add a local palette. Home, review v2 and #532 each defined a local palette, and the three had diverged within a week (below).

## Tokens

Dark is the reference. The values follow the owner-approved flat Home-aligned mock. The owner approved these light values and a direct switch without a feature flag.

| Token | Dark | Light | Use |
|---|---|---|---|
| `--bg` | `#101010` | `#fafafa` | page |
| `--panel` | `#151515` | `#f4f4f4` | hover row, side panels |
| `--raise` | `#222222` | `#eaeaea` | selected row, popovers |
| `--line` | `#2c2c2c` | `#d9d9d9` | hairlines, grid gaps |
| `--line-soft` | `rgba(255,255,255,.07)` | `rgba(0,0,0,.07)` | row separators |
| `--fg` | `#e7e7e7` | `#202020` | primary text, primary button fill |
| `--body` | `rgba(255,255,255,.83)` | `rgba(0,0,0,.82)` | running text |
| `--muted` | `rgba(255,255,255,.64)` | `rgba(0,0,0,.64)` | labels, secondary |
| `--faint` | `rgba(255,255,255,.46)` | `rgba(0,0,0,.58)` | meta, timestamps |
| `--ok` | `#8fd19e` | `#2f7d43` | merged, added lines |
| `--danger` | `#f07167` | `#c8423a` | conflict, failed, blocking |
| `--warn` | `#e0b45c` | `#9a6700` | needs you, partial |
| `--duck` | `#f5c84c` | `#f5c84c` | the Live dot and the logo only |
| `--ui` | `"Geist", "Inter", -apple-system, system-ui, sans-serif` | | UI text |
| `--mono` | `"Geist Mono", ui-monospace, "SF Mono", Menlo, monospace` | | labels, numbers, code |
| `--radius` | `0` | | every corner |

Terminal palettes, duck poses and the inbox/attention indicators are outside this system and keep their own values.

## Rules

1. Corners are square: `--radius` everywhere, buttons, inputs and tags included.
2. No cards. Regions are separated by 1px `--line` hairlines. Grids use `gap: 1px` over a `--line` background. Surfaces stay flat: no decorative gradients or shadows. Selection uses a plain grey row or an underline.
3. Colour carries meaning or isn't used. Amber means waiting on the owner, red means conflict, failure or blocking, green means merged or added. Greys are neutral and never tinted.
4. Duck yellow appears only on the Live dot and the logo.
5. Labels: `--mono`, 11px, 500, uppercase, letter-spacing .08em, `--muted`.
6. Text: `--ui` 14px/1.5, rows at 13.5px. Page titles 26px, weight 500, -.02em. Emphasis is weight 500, never 600–700.
7. Numbers (counts, ages, sizes, PR numbers, versions): `--mono`, `tabular-nums`.
8. Buttons: the primary is solid `--fg` with `--bg` text. All others are a 1px `--line` outline on a transparent fill, and hover brightens the outline to `--muted`.
9. Selection: tabs and nav get a 1px `--fg` underline. A selected row gets `--raise` and a 2px `--fg` left edge.
10. Lists are rows divided by `--line-soft`, with meta right-aligned in `--mono` `--faint`.
11. Focus: 1px `--fg` outline, 2px offset.
12. One icon set at one stroke width, or no icons. Keep the existing ducks; use consistent authored line icons for session navigation, with accessible names and labels on hover or keyboard focus.

## Migration audit on 2026-11-27 (before consolidation)

- Colours are already mostly tokenised: `theme.css` makes 492 custom-property references, and only 89 raw colour literals remain in other files (home.css 25, skillKits.css 11, sessionActionMenu.css 6, runtimeSetup.css 6, the rest ≤5).
- Shape and type aren't tokenised: 322 literal `border-radius` lines, 52 `box-shadow` lines, and 28 `font-family` declarations in `theme.css` alone.
- There are three local copies of the palette, already drifting:
  - Home (`home.css`, merged): `--m-line-soft`, `--m-danger`, faithful values.
  - Review v2 (#503): the same tokens renamed `--m-soft` and `--m-bad`.
  - Workspace (#532, draft): re-values the legacy names, with dark `--bg` `#101112` instead of `#0e0e0e`, green-tinted greys (`#555b56`, `#666b67`, `#1b1d1c`, against rule 3), and 3–4px radii (against rule 1). It also names `"Geist"`, which only resolves if Home's stylesheet has loaded.

## Migration path

The legacy names (`--text`, `--card`, `--border`, `--bg-soft`, …) become aliases of the Mono lab tokens inside `theme.css`. All 492 existing references then pick up the new values with no page edits, and pages drop the aliases one at a time. When none remain, the aliases are deleted.

Two names collide: `--bg` and `--muted` exist in both vocabularies. Mono lab's meaning wins. Before step 1 merges, check every `--muted` use: legacy `--muted` is a solid grey and the Mono lab one is a white alpha, so it changes on anything that isn't `--bg`.

## Guard

Add a test that fails when any `web/src/**/*.css` other than `theme.css` contains a hex colour, `rgb(`/`rgba(`, a non-zero `border-radius` or a `box-shadow` other than `none`, with a short allowlist for terminal palettes and ducks. Without it, the next page brings its own palette again.


## Implementation notes

- Legacy names resolve to the shared tokens; Home uses the canonical names directly. Review v2 compatibility aliases (`--m-soft` and `--m-bad` included) are provided at the root for its separately owned PR. Its local definitions must be removed when integrated.
- Circular status dots and loading indicators use `--radius-round`; UI corners use `--radius`. Pinned names retain the owner-approved condensed stack through `--ui-condensed`.
- Code syntax, PDF paper, chart series, session status and attention colors have named tokens at the root. These convey content or state and are not separate page palettes.
- The muted-alpha audit covered text, borders, SVG fills and status dots. Popovers and reading surfaces stay opaque. Meaningful selection/focus rings remain borders or outlines; no shadows supplement them.
- Optional native Glass remains a separate accepted change. Its surface overrides must update the shared tokens during integration; do not reintroduce a page-local palette.

## Owner refinement, 2026-11-29

The owner rejected the native raised sidebar, then approved the flat Home-aligned mock at `/tmp/duckterm-home-flat-mock/index.html`. Use plain black/white/grey surfaces, compact spacing and thin dividers. Color is reserved for meaningful status; no green surface wash, gradients, bevels or shadows.

Sessions retain 19px symbols in 40×34px controls for Terminal, Messages, Timeline, Inbox, Code explorer, Artifacts, PRs and Flows. Active tabs use an underline. Accessible names retain unread counts; labels work on hover and focus, dismiss with Escape, and stay outside the clipped terminal pane. Terminal palettes and the separately accepted Glass effect remain independent.

## Home density (owner-approved 2026-11-29)

Sessions and AGENTS.md use Home’s compact typography and controls: 13.5px reading text, 15px titles, 11px monospaced section labels, 12px control text, 12px/14px section insets, and quiet one-pixel dividers. Implement text sizes in rem so the interface-size preference still works. Standard desktop panes default to 264px agents and 320px context (286px/350px on large desktops); collapsed-panel widths remain independent. Preserve the existing narrow stacked layout.

Rules keep their content, scope, examples, exceptions and save/review safeguards. Extra scope narration and rule rationale expand on demand. Pencil controls retain accessible labels and hover/focus hints. Terminal fonts, colors, duck poses and lifecycle behavior remain independent.

AGENTS.md uses the shared `--info-muted` token for navigation/runtime labels and `--status-saved` for saved state. Pending changes use the existing amber tokens. Rule surfaces stay neutral; details and examples remain available on demand.
