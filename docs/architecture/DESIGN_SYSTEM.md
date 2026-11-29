# Design System (Phase 11)

Source of truth: `frontend/src/index.css` (tokens + component classes) and `frontend/src/components/ui.tsx` / `ops.tsx` (React primitives). No new UI dependency was added; Tailwind 4 utilities are used for layout only, and the legacy utility names (`bg-ink-*`, `text-fg*`, `border-line`, `text-accent`) now resolve to semantic tokens so every existing screen adopted the system without rewrites.

## Visual direction

Dark, information-dense operational console: flat surfaces, hairline borders, one accent (cyan) reserved for primary actions and current location, status colour only for status. Decorative gradients, glow shadows and backdrop blur from earlier waves were removed (cards, buttons, header, logo, page background).

## Tokens

| Group | Tokens |
|---|---|
| Surfaces (elevation) | `--surface-0` page · `-1` sidebar/header · `-2` cards/tables · `-3` inputs/table head · `-4` hover/selected · `--surface-overlay` |
| Text | `--text-1` (≈15.6:1 on surface-0), `--text-2` (≈10:1), `--text-3` (≈6.6:1, still ≥ 4.5:1 AA), `--text-on-accent` |
| Borders | `--border-1` hairline, `--border-2` controls, `--border-strong` hover |
| Accent & status | `--accent`, `--accent-strong`, `--accent-soft`, `--info`, `--good`, `--warn`, `--bad`, `--danger-fill` |
| Spacing | `--space-1…8` on a 4 px scale |
| Radii | `--radius-sm` 6 · `-md` 8 · `-lg` 12 · `-pill` |
| Elevation | `--shadow-1` resting · `-2` popover · `-3` dialog/toast |
| Motion | `--motion-fast` 120 ms · `--motion-base` 180 ms · `--ease`; all animation/transition disabled under `prefers-reduced-motion` |
| Type | `--font-size-xs…xl` (11.5 / 13 / 14 / 16 / 22 px), Inter/Segoe UI, tabular numerals in tables and KPIs |
| Layers | `--z-header` 20 · `--z-nav` 40 · `--z-overlay` 50 · `--z-toast` 60 |
| Breakpoints | sm 640 · md 768 · lg 1024 (sidebar docks) · xl 1280 |
| Charts | categorical series `--color-s1…s8` |

## Components

`Button` (primary/secondary/ghost/danger, busy state, ≥34 px), `Card`, `PageHeader`, `Badge`/status badges, `Kpi`, `Meter` (named progressbar), `Field`/`TextInput`/`SelectInput`/`DateInput` (label association, `aria-invalid`, error `role=alert`), `Modal` (labelled dialog, focus trap, Escape, restores focus, scroll lock), `Drawer`, `Tabs` (WAI-ARIA roving tabindex, arrow/Home/End), `Pagination`, `Tooltip`, `Notice` (status/alert roles), toasts, `Empty`, `ErrorState`, `Skeleton`, `Spinner`, `DataTable` (caption, scoped headers, keyboard-scrollable region), `.table-scroll` region wrapper used by every table, `Breadcrumbs`, `ConnectionBanner` + `useOnline`, charts (`components/charts.tsx`, `viz.tsx`).

## Application shell

Skip link → `#main-content`; sidebar grouped by function and filtered by **server-provided permissions** (and role, for courier-only entries); a page filter; breadcrumb with `aria-current`; organization switcher; customer-portal and platform-admin links only when the user has those grants; mobile drawer with `aria-expanded`/`aria-controls`, overlay, Escape closes and returns focus. Role-aware landing: couriers → My runs, finance managers → Billing, others → Live operations. Customers get a separate portal shell; platform operators a separate admin screen.

## Code splitting

Every page is a lazy chunk (`React.lazy` in `App.tsx`; esbuild ESM `splitting`). See `TEST_BASELINE.md` for measured sizes.
