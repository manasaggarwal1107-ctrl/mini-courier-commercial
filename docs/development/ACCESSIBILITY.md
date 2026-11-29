# Accessibility (Phase 11)

Target: WCAG 2.1 AA for staff, courier and customer screens.

## Implemented

Semantic landmarks (`nav` main/breadcrumb/pagination, `main`, `aside`), skip link, visible focus ring on every interactive element, keyboard-operable dialogs (focus trap, Escape, focus restore) and tabs (arrow keys), labelled form controls with error messages announced, `aria-invalid`, status vs. alert roles for notices, named progress bars, table captions and scoped headers, keyboard-focusable scroll regions for every wide table, `aria-live` for query answers and sync banners, reduced-motion support, forced-colors (Windows High Contrast) fallbacks, contrast tokens chosen ≥ 4.5:1, ≥ 44 px tap targets on courier actions, inline links underlined (not colour-only).

## Automated testing

`frontend/e2e/accessibility.spec.ts` runs axe-core (`@axe-core/playwright` 4.14.1, rules `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`) on sign-in, registration, public tracking and 10 workspace screens, in Chromium, Firefox and WebKit, and fails on any *serious* or *critical* violation. Component tests (`src/components/ui.test.tsx`) assert the ARIA contract of shared primitives.

The first run found and the wave fixed: link distinguishable by colour only (register page), non-focusable scrollable regions (Analytics and all table wrappers), unnamed progress bars (Plan & usage).

## Known gaps (manual review still required)

Automated checks catch only part of WCAG. Not yet done: screen-reader walkthroughs (NVDA/JAWS/VoiceOver/TalkBack), zoom-to-400 % reflow review of every screen, charts' text alternatives beyond the existing tables, `moderate`/`minor` axe findings triage, cognitive-load review of dense tables, and the planner/learning pages (legacy academic screens) which were not part of the scanned set. WebKit Tab-order to links cannot be automated on Windows (Safari keyboard model); verified on Chromium/Firefox only.
