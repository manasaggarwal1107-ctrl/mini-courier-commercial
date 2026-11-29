# Phase 01 Repository Audit

Audit date: 2026-11-27. Scope: checked-out repository source and configuration. No production endpoint, hosted database, or academic application/database was contacted. Findings describe source, not a live deployment review.

## Executive result

This is a working single-user algorithm demonstration / planner with substantial parcel, graph, reporting, learning, and benchmark functionality. It is not yet a commercial multi-tenant logistics product. It has no identity, authorization, tenant boundary, normalized business database, durable cloud storage guarantee, tracking, fleet, customer, billing, or operational dispatch workflow. Preserve the algorithm implementation and regression coverage while replacing the global state and establishing tenant-aware domain services in later phases.

## Repository identity and Git safety

**Phase 02 update:** after verifying local `HEAD`, `origin/main`, and `academic-original/main` were exactly the same commit, local `main` upstream was safely changed to `origin/main`. No refs/history/remotes were changed and nothing was pushed. The academic remote remains configured; do not push to it. The initial findings below describe the Phase 01 state.

- Root: `C:/Users/User/mini-courier-commercial`; branch `main`; HEAD `3809db0`.
- `origin` fetch/push URL is `https://github.com/manasaggarwal1107-ctrl/mini-courier-commercial.git`, matching the requested commercial repository.
- `academic-original` fetch/push URL is `https://github.com/manasaggarwal1107-ctrl/DAA-CAPSTONE.git`.
- Working tree was clean at inspection; at that time `main` tracked `academic-original/main`. HEAD was also shown as `origin/main` and `academic-original/main` in local refs. Phase 02 corrected the upstream to `origin/main` after equality verification.
- The README names the university DAA capstone; frontend branding says “DAA capstone”; commit history and shared refs reinforce that this checkout is derived from academic work. The commercial remote identity is verifiable, but the repository has not been cleanly separated at the Git-history/configuration level. Owner decision: establish a safe commercial-only branch/upstream and decide whether README/product identity/history should be independently reset/rebased in a later controlled action. Do not push until verified.
- No user modifications were present at the time of audit. 205 tracked paths were reported. Phase 02 changes are documented in `PHASE_02_IMPLEMENTATION_REPORT.md`.

## Inventory and evidence

Source: `backend/app/main.py`, `config.py`, `models.py`, `services/*`, `algorithms/*`; `frontend/src/*`; root `pyproject.toml`, backend requirements, frontend package manifest, scripts; sample data and docs. Existing docs include architecture, algorithms, tests, install guide, benchmarks, project/capstone material and screenshots. No Vercel JSON, Dockerfile, SQL migration, Alembic setup, database schema code, CI workflow, or lockfile was found in the inspected file inventory. No `.env` content was read.

The frontend source contains 9 pages: Dashboard, Parcels, Prioritisation/Sorting, Load planning/Knapsack, Road network, Route planner, Benchmark lab, Learning centre, Reports & export. Components include shared UI primitives, SVG charts, SVG graph canvas, trace/DP visualizations, and inline SVG icons. Navigation is a custom hash router in `App.tsx`; `store.tsx` is a React context for shared state and transient toasts; `api.ts` is a same-origin fetch wrapper. There is no React Router or other server-state/state library. Styling is Tailwind CSS 4 compiled by a custom esbuild script plus `index.css`; React 19 and TypeScript are declared, but there is no package lock. Parcel forms have client checks and server Pydantic remains authoritative. UI includes loading/error states and toasts; empty states are page-level. Responsive behavior exists in utility classes/mobile sidebar, but no automated accessibility or responsive tests were found. Source snippets use semantic nav/main and some ARIA labels/live regions; full keyboard/screen-reader audit is outstanding. No frontend unit test suite is present.

Backend is Starlette with Pydantic v2, module-level `app = create_app()`, synchronous `Store` calls behind async route handlers, and explicit `run_in_threadpool` only for selected CPU-heavy optimize/benchmark/report work. Services separate pipeline, store, dataset, learning, benchmark, export and report concerns, but route handlers directly orchestrate Store and services. There is no formal repository/service interface, dependency-injection lifecycle, auth middleware, CORS policy, request ID middleware, or structured logging configuration. `GZipMiddleware` is installed. Generic exceptions are logged and sanitized by `errors.py`.

## Persistence and data flow

At import/startup `create_app()` creates `Store`; its constructor calls `load()`. `config.py` reads `COURIER_DATA_DIR` (default `backend/data`), `DATABASE_URL`, and `COURIER_FRONTEND_DIST` once at import. With no DATABASE_URL, `Store.load()` reads `state.json`; absent/corrupt JSON is replaced by generated sample state. Each mutation takes an in-process `RLock`, changes a shared dictionary, then writes a temporary sibling `.tmp` and `os.replace`s it. Reads return deep copies for parcels/graph; settings returns a shallow copy. One process lock does not coordinate multiple workers/instances. Shared `.tmp` naming can race across processes. Concurrent read-modify-write can lose changes across processes.

If `DATABASE_URL` is present, code connects via psycopg and creates `public.courier_app_state` on startup with one singleton JSONB row seeded from sample data only if absent. Mutations are decorated to obtain `SELECT ... FOR UPDATE`, then store updates JSONB in the same connection context. Reads open a new connection. This is an optional single-document persistence path, not a normalized schema or confirmed production DB integration. No evidence found that production environment has DATABASE_URL; configuration values were not inspected. `create_app(data_dir=...)` explicitly disables DB mode, supporting isolated tests. The database path has no pool/lifespan management, migration system, tenant key, scoped queries, or connection health strategy.

For a request, Starlette matches a handler; `body()` parses JSON and Pydantic models validate most write payloads; handler calls Store/service/algorithm; Store applies in-memory or one-row JSONB mutation; JSONResponse or download returns the result. Reads from the shared state are not consistently snapshotted as one atomic unit. `reset_to_sample`, dataset generation, imports, settings, graph and parcel changes mutate global application state. Sample seed uses generated 24 parcels and 13 locations / 20 roads per checked-in docs; these are demonstration records, not business records.

## Existing product capability (verified source)

Parcel CRUD/search/filter/sort/import/export; dashboard summaries; graph edit/shortest path; capacity/depot/ETA settings; single-vehicle parcel selection and route generation; CSV/PDF reporting; generated datasets; algorithm learning traces; benchmarks. No real map provider, GPS ingestion, user/customer portals, organization/branch model, vehicle/courier roster, proof of delivery, notifications, invoice/payment processing, subscription service, external integration, or background job framework was found.

## Current quality baseline

Tests are pytest in `backend/tests`: algorithms, pipeline/store/models/import-export/report, API-level Starlette tests, and feasibility regression cases. Checked-in `docs/TESTING.md` and `docs/test-results-2026-11-24.txt` report 128 passed on Linux, Python 3.13.18, pytest 9.1.1. On this audit machine `python -m pytest -q` did not run: Python 3.15 reported `No module named pytest`. No package installation was attempted. Thus current execution result is **not run / unavailable**, not a pass or failure of assertions. Frontend typecheck/build/e2e were not run; npm PowerShell entry is blocked by execution policy, and dependency availability was not established. Minimum protected tests: all algorithm oracle tests, pipeline invariants (selection equals routed/deliverable set), store persistence/import/export, API validation/errors and a future tenant isolation integration suite.

## Priorities before implementation

1. Prevent accidental academic pushes: explicitly make commercial branch/upstream the only allowed working target in project workflow; owner decides handling of shared history and academic remote.
2. Decide initial hosting/data durability and whether current Vercel app is a demo only. Do not place business data in `/tmp` or singleton JSON state.
3. Build PostgreSQL normalized tenant-aware foundation and migrations before commercial workflows; do not carry singleton JSONB forward as the product model.
4. Implement identity, organization membership, roles, and enforce tenant scope centrally before exposing business records.
5. Convert route handlers into modular services/repositories while preserving algorithm contracts and golden tests.
6. Add reproducible pinned dependency manifests, CI, frontend checks, API/e2e tests, security review, and deployment runbook.

## Owner decisions

- Confirm Git history/remote handling and safe branch policy for the commercial clone.
- Confirm initial hosting provider and database provider/region, data retention, backup/RPO/RTO, and allowed budget.
- Confirm organization tenancy semantics (one company per workspace, multiple branches, membership/invitation, roles) and first commercial user journey.
- Confirm auth approach (managed identity vs application-owned), customer-facing tracking privacy, payment provider/currency/tax approach, and data residency requirements before those phases.
- Confirm product identity/rebranding requirements; README presently describes the academic project.

See companion architecture documents and `IMPLEMENTATION_TRACKER.md`. Prompt 02 should begin only after owner decisions about safe Git workflow and initial persistence target; it must remain schema-first and preserve source algorithms.
