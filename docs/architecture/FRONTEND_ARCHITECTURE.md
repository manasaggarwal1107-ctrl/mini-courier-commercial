# Frontend Architecture

## Verified stack and entry points

`frontend/package.json`: React/React DOM 19.2, TypeScript 6, Tailwind 4, esbuild 0.28. Entry is `frontend/src/main.tsx`; `frontend/scripts/build.mjs` bundles the SPA. No package lock was found. Backend serves built output from `frontend/dist` when present.

## Page and component inventory

| Page | Current user-facing capability |
|---|---|
| `pages/Dashboard.tsx` | Parcel/graph KPIs, charts, current optimization/benchmark summary |
| `pages/Parcels.tsx` | View/search/filter/sort and add/edit/delete parcels; CSV/JSON import/export |
| `pages/Sorting.tsx` | Priority ordering and Merge Sort trace |
| `pages/Knapsack.tsx` | Capacity what-if/load plan, DP table and reconstruction visualization |
| `pages/Network.tsx` | Edit locations/roads, view SVG graph, request shortest path |
| `pages/Route.tsx` | Run/review route legs, ETA and delivery feasibility model |
| `pages/Benchmarks.tsx` | Generate/run benchmark sizes and view/export timing results |
| `pages/Learn.tsx` | Algorithm concepts and interactive traces |
| `pages/Reports.tsx` | CSV and PDF report downloads |

Shared: `components/ui.tsx` primitives; `charts.tsx` custom SVG charts; `GraphCanvas.tsx` SVG graph; `viz.tsx` trace/DP displays; `icons.tsx` inline SVG icons. `store.tsx` React context holds state/result/loading/errors/running and toast queue. `api.ts` is a fetch wrapper with JSON parsing and structured API error mapping. `types.ts`, `lib.ts`, and `index.css` hold data types/helpers/global style. `App.tsx` defines nine-page navigation and mobile sidebar using URL hash; unknown hash falls back to Dashboard.

## Quality and gaps

Client-side parcel validation improves feedback but server is authoritative. The app shows initial loading/error states and toasts. Responsive utility styles and a collapsible mobile nav exist. Source has semantic landmarks, `aria-current`, button labels and live toast area, but there is no systematic accessibility audit. No frontend unit/component test suite or automated browser test is present in this checkout. The repository docs report a historical scripted Chromium walkthrough, not an assertion-based checked-in test. TypeScript strictness/compiler options need review; typecheck was not executed. Performance risks include global state refresh after writes, potentially large tabular/trace payloads, and no pagination/virtualization demonstrated. API types are handwritten and not generated from a versioned OpenAPI contract.

## Reuse recommendation

Keep the API wrapper, page-level decomposition, shared UI primitives, SVG graph/algorithm visualizers, and the current visual foundation where product discovery confirms fit. In Phase 11, introduce design tokens/components and operational layouts without rewriting domain workflows blindly. Add keyboard/focus/contrast checks, responsive tests, user-facing auth/tenant states, and assertion-based component/e2e coverage.
