# SWIFT Screening Connector — Design System (MASTER)

Global source of truth for the UI. Page-specific overrides live in `pages/<page>.md`
and win over this file. Implementation: `frontend/css/tokens.css` (tokens) and
`frontend/css/theme.css` (shared components). Never hard-code a hex value in a
component: use a semantic token.

## 1. Principles
- **Calm and trustworthy.** Blue-gray neutrals, one action blue, no decorative gradients.
- **Low eye strain.** No pure white (`#fff`) or pure black (`#000`) backgrounds in either mode.
- **Status never relies on colour alone.** Every status has an icon or text label as well.
- **Numbers line up.** Amounts, counts, scores and dates use tabular figures and are right-aligned in tables.
- **Direction-neutral.** CSS uses logical properties (`margin-inline-start`, `inset-inline-start`, `text-align: start`) so `dir="rtl"` works without separate stylesheets.
- **No external requests.** Fonts and CSS are served locally (bank network).

## 2. Colour tokens (WCAG AA verified)
Theme is set by `data-theme="light|dark"` on `<html>` (existing mechanism in `workspace.js`).

| Token | Light | Dark | Use |
|---|---|---|---|
| `--ds-canvas` | `#eef1f5` | `#0f151e` | Page background |
| `--ds-surface` | `#f9fafb` | `#161e29` | Cards, panels, inputs |
| `--ds-surface-sunken` | `#f2f4f7` | `#1b2532` | Table headers, code, wells |
| `--ds-surface-hover` | `#eef2f7` | `#1d2836` | Row/item hover |
| `--ds-border` | `#dce2ea` | `#2a3545` | Dividers, card borders |
| `--ds-border-control` | `#7a889c` | `#6a788c` | Input/checkbox borders (≥3:1) |
| `--ds-text` | `#17202c` | `#e4e9f0` | Primary text |
| `--ds-text-secondary` | `#334155` | `#c5cedb` | Labels, secondary text |
| `--ds-text-muted` | `#4d5b6e` | `#a1adbe` | Helper text, meta |
| `--ds-text-subtle` | `#5b697c` | `#909db0` | Least-emphasis text (still AA) |
| `--ds-primary` | `#2a5bb8` | `#7aa5f5` | Primary action background, links |
| `--ds-on-primary` | `#ffffff` | `#0b1424` | Text on primary |
| `--ds-primary-text` | `#2552a6` | `#8fb4f7` | Primary-coloured text |
| `--ds-primary-soft` | `#e4ebf7` | `#1c2a42` | Selected / info backgrounds |
| `--ds-success` / `-soft` | `#1b6e45` / `#e3f1e8` | `#6cc596` / `#14291f` | Clear, saved, online |
| `--ds-warning` / `-soft` | `#8a5100` / `#fbefd8` | `#e6b765` / `#2d2414` | Hold, review, pending |
| `--ds-danger` / `-soft` | `#b0243b` / `#f9e5e8` | `#f2909e` / `#311a20` | Hit, error, offline |
| `--ds-nav-bg` | `#14213a` | `#0b111a` | Sidebar (deep navy in both modes) |

Contrast checks: all text pairs ≥ 4.5:1 (most ≥ 5.3:1); control borders and focus ring ≥ 3:1.
Legacy variable names (`--ink`, `--blue`, `--teal`, `--amber`, `--rose`, `--line`, …) are
aliased to these tokens in `tokens.css` so existing page CSS keeps working.

### Design styles
Picked in the sidebar or on a page header ("Design style"); saved in the browser
(`localStorage.swift_style`) and applied as `data-style` on `<html>` before the page paints.
Implemented in `frontend/css/styles.css` (loaded last on every page). Each style is a different
visual language, not a recolour; status colours keep their meaning in every style.

| Style | Character | Case results list |
|---|---|---|
| Modern (default) | This document: blue-gray, navy sidebar | Worklist with score meters |
| Executive | Georgia serif headings, ivory paper, hairlines, navy + gold, 2-4px corners | Ledger, striped rows, double-rule header |
| Glass | Frosted translucent panels (backdrop blur) over a soft gradient, 20px corners | Floating glass rows |
| Bento | Bold 800 type, 24px tiles, solid colour metric tiles, pill buttons | Grid of result cards |
| Command center | Always dark, monospace, green signal colour, square outlines, dense | Dense console table |
| Minimal | No boxes or shadows, light sidebar, thin 40px headings, black + one accent | Plain rows on hairlines |

Colour pairs of every style are AA-verified. Glass falls back to solid panels when the browser has no
backdrop-filter or the user prefers reduced transparency. Command center ignores the light/dark switch.

## 3. Typography
- **Font:** Inter (variable, bundled at `frontend/vendor/fonts/InterVariable.woff2`, SIL OFL).
  Fallback: Segoe UI, system-ui. Arabic falls back to Segoe UI / Tahoma (Inter has no Arabic glyphs).
- **Monospace:** Cascadia Mono, Consolas, ui-monospace (SWIFT/XML text, BICs, references).
- **Numbers:** `font-variant-numeric: tabular-nums` on tables, KPIs and badges (`.num`, `.ds-num`).

| Token | Size / line-height | Use |
|---|---|---|
| `--ds-fs-xs` | 12px / 1.4 | Badges, captions (minimum size) |
| `--ds-fs-sm` | 13px / 1.45 | Table cells, helper text, labels |
| `--ds-fs-md` | 14px / 1.5 | Body, controls |
| `--ds-fs-lg` | 16px / 1.4 | Card titles (h2.h5) |
| `--ds-fs-xl` | 20px / 1.3 | Section titles |
| `--ds-fs-2xl` | 24px / 1.25 | Page title (h1) |
| `--ds-fs-3xl` | 30px / 1.15 | KPI values |

Weights: 400 regular, 500 medium, 600 semibold, 700 bold. Nothing else.
Uppercase eyebrows: 12px, 600, letter-spacing 0.06em (short labels only).

## 4. Spacing, radius, elevation, motion
- **Spacing (4px base):** `--ds-space-1` 4 · `-2` 8 · `-3` 12 · `-4` 16 · `-5` 20 · `-6` 24 · `-8` 32 · `-10` 40 · `-12` 48.
- **Radius:** `--ds-radius-sm` 6px (badges, chips) · `-md` 8px (buttons, inputs) · `-lg` 12px (cards, modals) · `-full` 999px (pills, dots).
- **Elevation:** `--ds-shadow-1` (cards), `--ds-shadow-2` (popovers, sticky), `--ds-shadow-3` (modals). Borders carry most separation; shadows stay soft.
- **Motion:** `--ds-dur-fast` 120ms, `--ds-dur` 180ms, `--ds-ease` standard. No movement on hover (no `translate`/`scale`). Everything off under `prefers-reduced-motion`.
- **Focus:** 2px solid `--ds-focus` ring with 2px offset on `:focus-visible`, never removed.

## 5. Icons
Lucide-style inline SVG (24 viewBox, stroke 2, round caps), 16px in nav/buttons, 14px inline.
Decorative icons get `aria-hidden="true"`; icon-only buttons need `aria-label`. No emoji.

## 6. Components (classes in `theme.css`)
- **Buttons:** `.btn-primary` (one per area), `.btn-outline-primary`, `.btn-outline-secondary`, `.btn-danger`. Min height 36px (`.btn-sm` 32px). Busy state: `aria-busy="true"` shows a spinner.
- **Forms:** visible `<label>` always; helper text `.form-text`; errors `.is-invalid` + `.invalid-feedback` linked with `aria-describedby`; required marker `.ds-required`.
- **Tables:** `.table` — sunken header, 13px cells, 44px rows; numbers `td.num` right-aligned (end-aligned in RTL); sortable headers `th[data-sort]` with a `<button>` and `aria-sort`.
- **Status:** `.ds-status--success|warning|danger|info|neutral` — tinted pill + icon + text label.
- **States:** `.ds-state` with `--loading`, `--empty`, `--error` modifiers (icon, title, message, optional action). Use `aria-busy` on the region while loading.
- **Alerts:** `.alert-success|warning|danger|info` with a leading icon.
- **Cards:** `.info-card` — surface, 1px border, radius-lg, 24px padding.
- **Navigation:** fixed sidebar (deep navy), `aria-current="page"` on the active link, skip link to `#main`.

## 7. Layout & responsive
- Content max width 1280px; page gutter 24px (16px under 576px).
- Breakpoints: Bootstrap defaults (576 / 768 / 992 / 1200). Sidebar becomes an overlay under 992px.
- Tables scroll horizontally inside `.table-responsive`, never the page.

## 8. Anti-patterns (do not)
- Gradients on buttons or brand surfaces · hover lift/scale · text under 12px · pure white/black backgrounds
- Colour-only status dots · placeholder-as-label · errors only at the top of a form
- Physical `left`/`right` properties in new CSS (use logical properties)
