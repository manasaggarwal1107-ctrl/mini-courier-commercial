# Handoff — after the remediation wave and full-system audit (2026-11-29)

Written 2026-11-29 by Claude Code. **This file is the single authoritative current status.** Historical detail lives in `WAVE_1_IMPLEMENTATION_REPORT.md`, `WAVE_2_IMPLEMENTATION_REPORT.md`, `FINAL_WAVE_IMPLEMENTATION_REPORT.md` and `REMEDIATION_AND_AUDIT_REPORT.md` (the latest: six acceptance remediations + full-system audit defect register). Those are records, not instructions.

## Project

**Mini Courier Commercial**: a multi-tenant courier/logistics SaaS grown from an academic DAA capstone planner. The academic algorithms (Merge Sort, 0/1 Knapsack, Dijkstra, Nearest Neighbour TSP, route heuristic in `backend/app/algorithms/`) are preserved unchanged and are never presented as an exact VRP solver.

- Repository `C:\Users\User\mini-courier-commercial`; GitHub `manasaggarwal1107-ctrl/mini-courier-commercial` (`origin`).
- Remote `academic-original` (DAA-CAPSTONE) is still configured: **never push to it; never touch the academic deployment or database.**
- **Superseded (2026-11-30):** the authoritative current state is `docs/development/FINAL_HANDOFF.md`. The release was committed as `98fd359`, merged into `main` by PR #1 (merge commit `f1fbc59`, 2026-11-29) and CI passed. Never `git reset`, `git clean` or `git checkout -- .`.

## Release status (2026-11-29)

- Release-candidate branch: `release/commercial-v1-candidate` on `origin` (commercial repository only), merged into `main` by the owner through PR #1 (merge commit `f1fbc59`). GitHub Actions ran and passed on 2026-11-29: run 46288372977 (push, release branch, 98fd359), 46290085173 (pull request #1) and 46290120915 (push to main, merge commit f1fbc59) - all three jobs (backend, frontend, browser) succeeded.
- **Production deployment: BLOCKED.** After the merge, Vercel automatically deployed `main` to production (2026-11-29 23:02 IST); that deployment returns HTTP 500 (`FUNCTION_INVOCATION_FAILED`) because no production database or secrets exist - the app fails closed. Before the merge, the linked Vercel project `mini-courier-commercial` served the legacy academic v1.0.1 app (anonymous JSON `/tmp` store). Its only production variable is `COURIER_DATA_DIR`. The release requires a managed PostgreSQL database with an owner role and a least-privilege runtime role, `COURIER_AUTH_SECRET`, `COURIER_PUBLIC_BASE_URL`, `COURIER_WEBHOOK_SIGNING_KEY`, SMTP and S3-compatible object storage — none exist, and the app fails closed without them (by design). Creating them is a provider/owner decision (`docs/deployment/ENVIRONMENT_CONFIGURATION.md`).
- The current legacy production deployment exposes planner endpoints without authentication (e.g. `GET /api/state` returns 200 anonymously); it predates the commercial security model.
- Commercial use of capstone-derived code (shared public history with the academic repository, no LICENSE file) remains a legal/owner question (`docs/legal/LEGAL_AND_COMMERCIAL_REVIEW.md`).

## Status of all 15 phases

| Phase | Name | Status | Evidence / what remains |
|---|---|---|---|
| 01 | Repository audit | IN PROGRESS | Owner decisions on provenance/branding/publication pending (`REPOSITORY_AUDIT.md`) |
| 02 | Backend & DB foundation | VERIFIED | Wave 0/1 evidence |
| 03 | Identity & access | VERIFIED | + Phase 12 hardening (key rotation, sessions, verified-email invites) |
| 04 | Shipments | VERIFIED | |
| 05 | Fleet & dispatch | VERIFIED | |
| 06 | Route optimisation | VERIFIED (heuristic, straight-line distances) | Road-network provider awaits approval |
| 07 | Delivery operations & tracking | VERIFIED | Object store/provider pending |
| 08 | Customer portal | VERIFIED | Invitation-only |
| 09 | Finance & billing | VERIFIED (manual payments) | No payment gateway |
| 10 | Analytics | VERIFIED | |
| 11 | Design system & frontend | VERIFIED (final-wave scope) | Manual screen-reader review and device performance not done |
| 12 | Security & reliability | VERIFIED (local scope) | RLS under restricted role; drill; production PITR/monitoring/pen test pending |
| 13 | AI & intelligence | VERIFIED (rule-based scope) | No trained model, no live provider, synthetic evaluation only |
| 14 | Mobile & integrations | VERIFIED (PWA + API scope) | Native app, background sync, live third-party providers not built |
| 15 | Commercialization & release | IMPLEMENTED — NOT RELEASED | CI run, prices, payment provider, production platform, legal review, release approval |

## Architecture (decided — keep)

Modular monolith: Starlette + Pydantic + SQLAlchemy 2 + Alembic + psycopg 3 + PostgreSQL 17; React 19 + TypeScript + Tailwind 4 (esbuild ESM, code-split), same origin, PWA. Request pipeline `api/framework.py`: body cap → origin/CSRF → authenticate (cookie JWT with `kid`, or org API key) → tenant from membership → **RLS bind** → permission → subscription write gate → handler in one transaction → structured access log. PostgreSQL also backs the rate limiter, idempotency, job queue (`scripts/run_worker.py`), usage metering. Two DB roles: owner (migrations) and runtime (app/worker; RLS applies). Details: `docs/architecture/*` (SYSTEM, SECURITY, THREAT_MODEL, DATABASE, API, DESIGN_SYSTEM, AI, MOBILE_STRATEGY, COMMERCIAL_MODEL).

## Database

- Alembic head **`20261129_0011`** (`0009` RLS + SECURITY DEFINER helpers; `0010` AI audit, API keys, webhooks, plans/subscriptions/usage, support grants, requests, billing events; `0011` tenant composite FKs for two planner columns + global tracking-number check; 0008/0010 downgrades refuse while records exist). `CURRENT_SCHEMA_REVISION` must equal head. Migrations never run automatically.
- Local dev DB (Compose `postgres`, `127.0.0.1:55433`, volume `courier_postgres_data` — never delete) was upgraded additively 0008 → 0010 on 2026-11-29 and 0010 → 0011 on 2026-11-29, each after a safety dump (scratchpad, not in the repo); rows unchanged (6 users, 5 organizations, 5 shipments, 24 parcels, 13 locations; no cross-tenant planner references existed). Its organizations have no subscription row → treated as legacy/unmetered.
- **Dev caveat:** `.env` still connects the app as the superuser `courier_dev`, so RLS is bypassed in local development (the app logs a warning). To develop under RLS: set `COURIER_APP_DB_PASSWORD`, run `python scripts/db_roles.py create --role courier_app --password-env COURIER_APP_DB_PASSWORD` (owner URL in `COURIER_MIGRATION_DATABASE_URL` or `COURIER_DATABASE_URL`), then point `COURIER_DATABASE_URL` at `courier_app` and keep the owner URL in `COURIER_MIGRATION_DATABASE_URL` for Alembic. After each migration: `python scripts/db_roles.py grant --role courier_app`.

## Run it

```powershell
docker compose up -d postgres          # start Docker Desktop first if needed
. .\scripts\load-dev-env.ps1
Push-Location backend; ..\.venv\Scripts\python.exe -m alembic upgrade head; Pop-Location
cd frontend; npm install; npm run build; cd ..
Push-Location backend; ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000; Pop-Location
.\.venv\Scripts\python.exe scripts\run_worker.py --interval 10   # notifications + webhooks
```

## Test commands and last results (executed 2026-11-29)

| Command | Result |
|---|---|
| `powershell -File scripts\run-postgres-tests.ps1` | **439 passed, 0 skipped** (as restricted runtime role) |
| `powershell -File run-tests.ps1` | 412 passed, 27 skipped (PostgreSQL-only) on SQLite |
| `cd frontend; npm run typecheck; npm run test:unit; npm run build` | pass / 24 passed / pass |
| `powershell -File scripts\run-e2e.ps1` | **47 passed** (Chromium, Firefox, WebKit 13 each; Pixel 7, iPhone 14 4 each; axe; 6-role walkthrough; expired-session recovery) |
| `scripts\evaluate_ai.py` | gates pass (synthetic data) |
| `scripts\backup_restore_drill.py` | PASSED |
| `pip-audit` / `npm audit` | 0 known vulnerabilities |
| `.github/workflows/ci.yml` | **executed on GitHub, passed** (runs 46288372977, 46290085173, 46290120915) |

## External services — none connected

Object storage (S3 adapter, unverified live), SMTP (untested live), subscription billing (sandbox simulator), invoice payments (manual only), AI model (rules only), maps/geocoding/road routing/SMS/accounting (not connected). Nothing is presented as live.

## Owner decisions / authorisations needed

1. Commit and push authorisation (suggest a branch + PR to `origin` only); first CI run.
2. Provenance/branding before publication.
3. Hosting platform(s), managed PostgreSQL with PITR, object-storage provider, SMTP relay, log/monitoring provider.
4. Plan prices and commercial terms; subscription payment provider (sandbox first); invoice payment gateway.
5. Retention schedule (proofs, coordinates, audit, sessions, usage, backups) and legal review items (`docs/legal/LEGAL_AND_COMMERCIAL_REVIEW.md`).
6. MFA/SSO scope; penetration-test vendor; paid routing/geocoding provider; any live AI provider.

## Critical safeguards (unchanged)

No production DB access, deployments, pushes or commits without explicit authorisation; never touch the academic repo/deployment/DB; never print `.env` or credentials; every new tenant table needs `organization_id`, composite FKs, `TenantRepository`, **RLS policy** (a test enforces it) and cross-tenant tests; schema changes only via reviewed reversible Alembic migrations run by the owner role; never invent data, predictions, provider integrations or test results; nothing is VERIFIED without executed evidence.
