# HDT Shared UI — TU/e Digital Twin Design System

Single source of truth for the look & feel of both frontends
(`code/user_interface`, `code/management_interface`). Adapted from the
**TU/e Digital Twin Design System** (claude.ai/design).

## Files

| File | What it is |
|------|------------|
| `tokens.css` | The token layer — colour ramps, semantic light/dark vars, spacing, radii, elevation, motion, type scale. **The thing you usually edit.** |
| `compat.css` | Bridge that maps legacy variable names (`--primary-color`, `--text-muted-light`, …) onto the new tokens so existing components restyle automatically. |
| `base.css` | Shared component/utility classes (`.glass`, `.btn*`, `.sidebar`, `.status-*`, `.section-card*`, `.state-*`, tables, forms) built on the tokens. |
| `primitives.jsx` | Shared React components: `PageHeader`, `SectionCard`, `StateMessage`, `JsonBlock`. |
| `AppShell.jsx` | Shared app shell + sidebar. Both apps render `<AppShell brand navSections user>` around their `<Routes>`; the mobile hamburger/overlay is built in. Each app keeps its own title + accent. |
| `widgets/` | Shared **display widgets** (`WidgetBase`, `ScalarPanel`, `TimeSeriesPanel`, `MetricSetPanel`, `ClassificationPanel`, `DiagnosisStrip`, `BodyMapLayer`) + `displayColor.js` + `widgets.css`. Import via `@ds/widgets`. The user app re-exports these from `src/viz/panels/`; the management dashboard-builder previews render them with sample data. |

These four files are **vendored** into each app at `src/design-system/`
(git-ignored, generated) by `scripts/sync-design.mjs`, which runs automatically
on `npm run dev` / `npm run build` (`predev` / `prebuild` hooks) and once in
`start_demo.sh`.

## The palette (blend direction)

- **Neutrals, spacing, type, elevation, motion** → TU/e clinical tokens (shared).
- **Signature accent** → per app, via `src/theme.css`:
  - `user_interface` → **health green** (`--accent: var(--health)`)
  - `management_interface` → **tech blue** (`--accent: var(--tech)`)
- **Scarlet** (`--brand` / `--danger`) is a *stamp only* — alerts, destructive
  actions, rules. Never a fill colour.
- **Links & focus rings** are tech-blue in both apps (design-system rule).

## The accent contract

`base.css` never hardcodes a colour. Everything app-specific reads four vars:

```css
--accent        /* primary buttons, active nav, .status-active, accents      */
--accent-hover  /* hover state                                               */
--accent-bg     /* tinted backgrounds (active nav, badges)                   */
--accent-line   /* tinted borders                                            */
```

## How to change a design

- **Re-theme one app** → edit that app's `src/theme.css` (one file), e.g. point
  `--accent` at a different ramp. Re-run the app; the whole app re-themes.
- **Change a global token** (a neutral, a radius, the body font) → edit
  `tokens.css` here, then re-sync (`npm run dev` does it, or
  `node scripts/sync-design.mjs` in an app, or `start_demo.sh`).
- **Add/adjust a shared component class** → edit `base.css`.
- **Switch fonts back to the old stack** → change `--font-sans` in `tokens.css`.

## Type

`Noto Sans` (UI/body) · `Charter` (math/serif) · `Noto Sans Mono` (data, code,
timestamps). Loaded from Google Fonts / jsDelivr by `tokens.css`.
