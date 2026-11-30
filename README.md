# Mini-Courier Planner

**Intelligent Delivery & Package Optimisation System** - capstone project for *Design & Analysis of Algorithms (ETCCDA302)*, K.R. Mangalam University.

A courier-planning web application that takes delivery parcels and a road network and produces a load plan and a delivery route using four hand-written algorithms:

| Stage | Algorithm | Where |
|---|---|---|
| Prioritise parcels | Merge Sort (stable, manual) | `backend/app/algorithms/sorting.py` |
| Choose what fits in the vehicle | 0/1 Knapsack, dynamic programming (1-D, capacities descending) | `backend/app/algorithms/knapsack.py` |
| Shortest road distances | Dijkstra with a hand-written binary min-heap | `backend/app/algorithms/graph.py` |
| Delivery tour | Nearest Neighbour TSP heuristic on Dijkstra distances | `backend/app/algorithms/tsp.py` |

Merge Sort, Knapsack and Dijkstra use no `sorted()`, `heapq`, NetworkX, SciPy or optimisation library (tests use `sorted()`, `heapq` and brute force only as *oracles*). The Nearest Neighbour code picks the next stop with a linear minimum scan; it calls `sorted()` only to order candidate and error lists for the optional trace/reporting, never to select a stop.

## Quick start (Windows 10/11)

```powershell
.\start.ps1        # or double-click start.bat
```
Opens http://127.0.0.1:8000. Create an account (and your organization) on first use; every business and planner screen requires sign-in and is scoped to your organization. Configure local PostgreSQL and apply migrations first: [local development guide](docs/development/LOCAL_DEVELOPMENT.md).

## What is implemented

Dashboard (KPIs and 4 charts) - Parcel management (add/edit/delete/search/filter/sort, CSV/JSON import and export, row-level validation messages) - Prioritisation page with Merge Sort trace - Load planning page with DP table and reconstruction path - Road network editor with Dijkstra path finder - Route planner with ETA model - Benchmark lab (6 dataset sizes, real `perf_counter` timings, tracemalloc peaks, CSV export) - Learning centre (concept, pseudocode, recurrence, complexity, live traces, viva questions) - Reports (CSV exports and a PDF report).

### Commercial platform (Waves 1–2)

Multi-tenant organizations, roles and secure sessions; shipments and parcels; couriers, vehicles and dispatch; **heuristic multi-vehicle route optimisation** from real dispatch assignments (capacity, pickup-and-delivery, time windows, versioned plans, nearest-neighbour baseline); **courier app** with idempotent, ordered delivery events and proof of delivery; **live operations board**; privacy-safe **public tracking**; **customer portal** (requests, tracking, invoices); **billing** (rate cards, tax components, pricing snapshots, invoices, credit notes, manual payments and allocations — no payment gateway); **analytics** with documented KPI formulas and CSV exports. The academic algorithms above are preserved unchanged.

### Final wave (Phases 11–15)

**Security & reliability:** PostgreSQL Row-Level Security under a least-privilege runtime role (the app refuses to run in production as a role that bypasses it), signing-key rotation, session management, structured redacted logs with request ids, S3-compatible private storage adapter, hardened headers, supervised worker with retries/dead letter, an executed backup/restore drill. **Design system:** tokens and accessible primitives, code-split bundle, axe-tested screens on Chromium/Firefox/WebKit and phone profiles. **AI assistance (rule-based, audited, human-approved):** ETA delay risk, exception triage, controlled analytics questions (no generated SQL), baseline forecasts. **Mobile & integrations:** installable PWA with an offline courier action queue and idempotent sync; scoped API keys; signed, retried webhooks. **Commercial foundation:** concept plans, trials, entitlements, idempotent usage metering, sandbox billing webhook, organization and platform administration with audited support access.

**Not production-ready yet** — see [production readiness](docs/development/PRODUCTION_READINESS.md): the commercial release is merged into `main` (PR #1, merge commit `f1fbc59`) and CI passes on GitHub, but no production database, secrets, SMTP or object storage exist, no external providers (storage, email, payments, maps, AI) are connected, and prices and legal documents are not approved. The automatic Vercel deployment of the merge returns HTTP 500 because production is not configured (see the final handoff). **Run it locally at zero cost** with the [local demonstration guide](docs/development/LOCAL_DEMONSTRATION_GUIDE.md). Start with the [final handoff](docs/development/FINAL_HANDOFF.md).

## IMPORTANT: deviations from the original brief

The original brief asked for FastAPI, Vite and Recharts/Lucide. The build environment had **no network access**, so those packages could not be installed or tested. The delivered stack is what was actually built and run:

| Brief | Delivered | Note |
|---|---|---|
| FastAPI | **Starlette** + Pydantic v2 + uvicorn | FastAPI is itself built on Starlette; the route handlers are plain async functions and port over easily |
| Vite | **esbuild** bundler + Tailwind CSS 4 compiler (`frontend/scripts/build.mjs`) | React 19 + TypeScript, as requested |
| Recharts | Small dependency-free **SVG charts** (`frontend/src/components/charts.tsx`) | |
| Lucide icons | **Inline Lucide-style SVG icon set** (`frontend/src/icons.tsx`) | |
| Persistence | **PostgreSQL**, SQLAlchemy 2 + Alembic + Psycopg 3 | Normal app mode; legacy JSON adapter is test-only |
| Matplotlib/Plotly | Matplotlib (PDF report figures, benchmark PNGs) | |

All of these are replaceable; they were *not* silently swapped, and this table is the full list.

## What was and was not verified

* **Final wave (Phases 11–15, 2026-11-29):** 392 backend tests passed on PostgreSQL 17 *as the least-privilege runtime role* (371 + 21 PostgreSQL-only skips on SQLite); 16 frontend unit/component tests; 39 browser tests across Chromium, Firefox, WebKit and phone profiles incl. axe accessibility scans; AI evaluation (synthetic) and backup/restore drill pass; dependency audits clean. Details: [final wave report](docs/development/FINAL_WAVE_IMPLEMENTATION_REPORT.md).
* **Wave 2 (Phases 06–10, 2026-11-28):** route optimisation, delivery operations and public tracking, customer portal, finance and billing, analytics. Backend suite: 325 passed on PostgreSQL 17 (314 + 11 PostgreSQL-only skips on SQLite); 4 Playwright browser scenarios pass; frontend type check and build pass. Details: [Wave 2 report](docs/development/WAVE_2_IMPLEMENTATION_REPORT.md).
* **Wave 1 (Phases 03–05, 2026-11-27):** multi-tenant identity and RBAC, shipments, fleet and dispatch. Backend suite: 225 passed on PostgreSQL 17 (220 + 5 PostgreSQL-only skips on SQLite); frontend type check and build pass. Details: [Wave 1 report](docs/development/WAVE_1_IMPLEMENTATION_REPORT.md).
* **Phase 02 backend tests:** 138 passed on Windows/Python 3.13.7 (all still pass after Wave 1).
* **CI:** GitHub Actions ran and passed on 2026-11-29: run 46288372977 (push, release branch, 98fd359), 46290085173 (pull request #1) and 46290120915 (push to main, merge commit f1fbc59) - all three jobs (backend, frontend, browser) succeeded.
* **Not verified:** Python 3.12 runtime, any live external provider, and any production configuration or deployment. SQLite does not substitute for PostgreSQL migration/runtime testing.
* Benchmark numbers are real measurements from one Linux machine; yours will differ.

## Design decisions worth knowing

* **Weights and values are whole numbers** (kg and currency units). The knapsack table is indexed by integer capacity, so fractional weights are rejected with a clear message.
* Effective value = `value x priority`; knapsack maximises the sum of effective values.
* The **ETA / "on time or late" figures are a model** (`distance / speed + minutes per stop`), not measurements.
* Nearest Neighbour is an **approximation**; the UI and docs say so.
* **Reachability is checked before selection.** Parcels whose destination is unknown or unreachable from the depot are classified *undeliverable*, excluded before the knapsack (so they use no capacity and add no value), listed separately in the UI, exports and PDF, and never routed. Selected weight, selected value and the route always describe the same parcels.

## Documentation

| File | Content |
|---|---|
| [CHANGELOG.md](CHANGELOG.md) | What changed in v1.0.1 and why |
| [docs/PROJECT_REPORT.md](docs/PROJECT_REPORT.md) | Report mapped to the five assignment phases |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System architecture, API, data model |
| [docs/ALGORITHMS.md](docs/ALGORITHMS.md) | Algorithms, pseudocode, recurrences, complexity |
| [docs/TESTING.md](docs/TESTING.md) | Test-case documentation and results |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Measured benchmark results vs theory |
| [docs/VIVA.md](docs/VIVA.md) | Viva questions and answers |
| [docs/INSTALL_AND_RUN.md](docs/INSTALL_AND_RUN.md) | Install, run, test, demo workflow |
| [docs/development/LOCAL_DEVELOPMENT.md](docs/development/LOCAL_DEVELOPMENT.md) | PostgreSQL, Python, migrations, tests, and explicit sample import |
| [docs/development/DATABASE_MIGRATIONS.md](docs/development/DATABASE_MIGRATIONS.md) | Explicit Alembic workflow and safety boundaries |
| [docs/screenshots/](docs/screenshots/README.md) | Screenshots of the running application |
| `sample_data/` | Sample parcel CSV/JSON (10/24/50/100), road network, invalid-import examples |

## Folder structure

```
backend/app/algorithms   sorting, knapsack, graph (+heap, Dijkstra), tsp   (pure Python)
backend/app/db           SQLAlchemy engine, base and ORM models
backend/app/repositories  SQL queries and transaction boundaries
backend/app/services     planner service, algorithms pipeline, reports, benchmark, exports
backend/migrations       explicit Alembic migrations
backend/tests            pytest suite (138 tests)
frontend/src             React + TypeScript UI;  frontend/dist = prebuilt bundle
sample_data  scripts  docs  start.ps1  start.bat  run-tests.ps1
```

## Future improvements (not implemented)

Christofides tour improvement for the academic planner, real road-network/map data, a payment gateway, mobile apps, and a user-selectable second sorting algorithm in the UI (see the [master roadmap](docs/development/MASTER_ROADMAP.md)). Authentication, tenant isolation, shipments, fleet and dispatch were added in Wave 1; multi-vehicle time-window routing (2-opt/Or-opt), delivery operations, customer portal, billing and analytics in Wave 2. PostgreSQL is verified locally; nothing has been deployed with this code.
