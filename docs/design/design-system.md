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

Dark is the reference. The light values are the ones Home shipped in #501. The owner approved these light values and a direct switch without a feature flag.

| Token | Dark | Light | Use |
|---|---|---|---|
| `--bg` | `#0e0e0e` | `#fafafa` | page |
| `--panel` | `#191919` | `#f2f2f2` | hover row, side panels |
| `--raise` | `#262626` | `#e8e8e8` | selected row, popovers |
| `--line` | `rgba(255,255,255,.12)` | `rgba(0,0,0,.12)` | hairlines, grid gaps |
| `--line-soft` | `rgba(255,255,255,.07)` | `rgba(0,0,0,.07)` | row separators |
| `--fg` | `#ededed` | `#171717` | primary text, primary button fill |
| `--body` | `rgba(255,255,255,.83)` | `rgba(0,0,0,.82)` | running text |
| `--muted` | `rgba(255,255,255,.64)` | `rgba(0,0,0,.64)` | labels, secondary |
| `--faint` | `rgba(255,255,255,.46)` | `rgba(0,0,0,.5)` | meta, timestamps |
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
2. No cards. Regions are separated by 1px `--line` hairlines. Grids use `gap: 1px` over a `--line` background. Depth uses root-defined hairline, selected-control and floating-menu shadows; no page-local shadow values.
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

Add a test that fails when any `web/src/**/*.css` other than `theme.css` contains a hex colour, `rgb(`/`rgba(`, a non-zero `border-radius` or a `box-shadow` that is neither `none` nor one of the approved root shadow tokens, with a short allowlist for terminal palettes and ducks. Without it, the next page brings its own palette again.


## Implementation notes

- Legacy names resolve to the shared tokens; Home uses the canonical names directly. Review v2 compatibility aliases (`--m-soft` and `--m-bad` included) are provided at the root for its separately owned PR. Its local definitions must be removed when integrated.
- Circular status dots and loading indicators use `--radius-round`; UI corners use `--radius`. Pinned names retain the owner-approved condensed stack through `--ui-condensed`.
- Code syntax, PDF paper, chart series, session status and attention colors have named tokens at the root. These convey content or state and are not separate page palettes.
- The muted-alpha audit covered text, borders, SVG fills and status dots. Popovers and reading surfaces stay opaque. Meaningful selection/focus rings remain borders or outlines; depth shadows supplement them.
- Optional native Glass remains a separate accepted change. Its surface overrides must update the shared tokens during integration; do not reintroduce a page-local palette.

## Owner refinement, 2026-11-28

The owner approved the symbols-and-depth preview, then explicitly removed the green hue: black, white and greys supply depth; color is reserved for meaning. The current Home screenshot is the reference for compact structure, thin dividers and restrained status color. Keep its layout; do not add tinted widget backgrounds or decorative gradients.

Sessions use 19px icons in 40×34px controls for Terminal, Messages, Timeline, Inbox, Code explorer, Artifacts, PRs and Flows. Accessible names retain unread counts; tooltip labels work on hover and focus, dismiss with Escape, and stay outside the clipped terminal pane. Neutral gradients and canonical shadows distinguish navigation, selections and floating menus. Terminal palettes and the separately accepted Glass effect remain independent.
