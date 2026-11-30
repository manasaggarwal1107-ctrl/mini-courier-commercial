# Final handoff: Mini Courier Commercial

**This is the single authoritative handoff (2026-11-30).** It supersedes the "current state"
sections of `HANDOFF.md`, `PRODUCTION_READINESS.md` and earlier reports, which remain as history.
Evidence for every "verified" statement is in
[`ZERO_BUDGET_READINESS_REPORT.md`](ZERO_BUDGET_READINESS_REPORT.md).

**Status in one sentence:** the multi-tenant SaaS is complete as software, merged into `main`, green
in CI, and runs end to end locally at ₹0 with a synthetic demo. It is **not launched and not
production-ready**: there is no production infrastructure, and the automatic Vercel deployment of
`main` fails closed with HTTP 500.

## 1. Where things stand

| | Value |
|---|---|
| Repository | `C:\Users\User\mini-courier-commercial` → `origin` https://github.com/manasaggarwal1107-ctrl/mini-courier-commercial |
| `main` (GitHub) | `f1fbc59`: merge of PR #1 (`release/commercial-v1-candidate` @ `98fd359`), 2026-11-29 |
| Local checkout | branch `release/commercial-v1-candidate` @ `98fd359` (same tree as `origin/main`), plus the **uncommitted** zero-budget work listed in section 6 |
| CI | GitHub Actions passed: runs 46288372977, 46290085173, 46290120915 (backend, frontend, browser) |
| Migration head | **`20261129_0011`** (single head); local dev DB at head |
| Academic repository | `academic-original` (DAA-CAPSTONE): never pushed or modified; academic algorithms unchanged (0-line diff) |
| Production | Vercel `mini-courier-commercial`, auto-deployed from `main` on 2026-11-29 → HTTP 500 (no database or secrets configured) |

## 2. Complete and verified

* **The 15 implementation phases:** identity/RBAC, shipments, fleet/dispatch, route optimisation,
  delivery operations and tracking, customer portal, finance, analytics, design system/PWA,
  security/RLS, rule-based AI, mobile/offline and integrations, plans/metering/platform admin.
  Verified by the backend, frontend and browser suites and by CI.
* **Zero-budget local environment** (this work): `local-migrate`, `local-up`, `local-status`,
  `local-down` and the worker supervisor. Verified on the real dev DB, including crash restart,
  configuration-error refusal, stale-PID safety, half-running recovery, port conflict, piped start,
  graceful stop and data preservation.
* **Synthetic idempotent demo** covering all 15 areas: verified on a clean disposable database (three
  identical runs) and on the dev DB (second run created nothing).
* **SMTP-free development email** (dev outbox) with honest delivery reporting, and invitation tokens
  no longer returned when an email exists.
* **Security fix:** a hosted (Vercel) deployment can no longer fall back to development mode when
  `APP_ENV` is unset.
* **Documentation** corrected to the verified release state.

## 3. Incomplete or not verified

| Item | State |
|---|---|
| Production deployment | **BLOCKED**: no infrastructure (section 5) |
| Live email, object storage, payments, maps, AI providers | not connected (S3 adapter and SMTP sender are implemented but untested against live services) |
| SMS, accounting integration, live payment provider, road-distance provider | **not implemented** |
| MFA, data retention, per-table runtime grants, storage limits, webhook DNS-rebinding defence | open (security follow-ups) |
| Prices, terms, privacy policy, licensing of capstone-derived code | **owner and legal decisions** |
| Python 3.12 runtime, load/performance testing, third-party penetration test | not done |
| This work's changes | **uncommitted** (section 6); the owner decides whether to commit and push them |

## 4. Important commands

```powershell
# local, zero cost (see LOCAL_DEMONSTRATION_GUIDE.md)
powershell -ExecutionPolicy Bypass -File scripts\local-migrate.ps1   # explicit: backup + migrate + runtime role (first time / new migrations)
powershell -ExecutionPolicy Bypass -File scripts\local-up.ps1        # start (refuses unless at head and RLS enforced)
powershell -ExecutionPolicy Bypass -File scripts\local-status.ps1    # health (exit 0 = healthy)
powershell -ExecutionPolicy Bypass -File scripts\local-demo.ps1      # synthetic demo (idempotent)
powershell -ExecutionPolicy Bypass -File scripts\local-down.ps1      # stop (data kept; never removes volumes)

# tests (none touch the dev database)
powershell -File scripts\run-postgres-tests.ps1     # backend on a disposable PostgreSQL DB, as the restricted role
powershell -File run-tests.ps1                      # backend on SQLite (regression)
cd frontend; npm run typecheck; npm run test:unit; npm run build; cd ..
powershell -File scripts\run-e2e.ps1                # Playwright: Chromium, Firefox, WebKit, Pixel 7, iPhone 14
.\.venv\Scripts\python.exe scripts\backup_restore_drill.py   # backup/restore drill on disposable databases
```

Demo accounts: `owner|dispatcher|courier|viewer|customer|platform@demo.mini-courier.test`. The
password is in the demonstration guide (local demo only).

## 5. Production deployment blockers (what the owner must do first)

1. **Decide the production database and budget.** No free tier is suitable for a commercial SaaS (see
   the readiness report, section 9). It needs managed PostgreSQL 17 with backups, an **owner role**
   for migrations and a **runtime role** created with `scripts/db_roles.py create`
   (NOSUPERUSER/NOBYPASSRLS).
2. **Set the production variables** (all checked at start-up; the app refuses to serve without them):
   `APP_ENV=production`, `COURIER_DATABASE_URL` (runtime role), `COURIER_AUTH_SECRET` (≥ 32 chars),
   `COURIER_PUBLIC_BASE_URL` (https), `COURIER_WEBHOOK_SIGNING_KEY` (≥ 32 chars), `COURIER_SMTP_*`,
   `COURIER_OBJECT_STORAGE=s3` plus bucket credentials. Remove the legacy `COURIER_DATA_DIR`.
3. **Migrate explicitly** as the owner role (`alembic upgrade head`), then run
   `db_roles.py grant` and `db_roles.py check` (must print `enforced=True`).
4. **Run a persistent worker** (`scripts/run_worker.py`) on a host that supports long-running
   processes. Vercel Functions do not; Vercel Hobby also prohibits commercial use.
5. **Make the legal and commercial decisions:** licence and provenance, prices, terms, privacy,
   retention, MFA.
6. **Current production:** the auto-deployment from `main` returns HTTP 500. Decide whether to roll
   back to the previous deployment (note: that was the legacy app with an **unauthenticated**
   `/api/state`; a rollback would re-expose it), or to pause the project, or to leave it failing
   closed until step 2 is done. This work changed nothing on Vercel.

## 6. Changes made by the zero-budget work (uncommitted)

Created:
* `scripts/local-common.ps1`, `local-migrate.ps1`, `local-up.ps1`, `local-down.ps1`,
  `local-status.ps1`, `local-demo.ps1`, `worker-supervisor.ps1`, `local_env.py`, `local_demo.py`
* `backend/tests/test_dev_outbox.py`, `backend/tests/test_hosted_environment.py`
* `docs/development/ZERO_BUDGET_READINESS_REPORT.md`, `LOCAL_DEMONSTRATION_GUIDE.md`,
  `FINAL_HANDOFF.md`

Modified:
* Backend:
  * `backend/app/services/email.py` (dev outbox, delivery labels)
  * `backend/app/core/settings.py` (outbox setting; hosted-environment fail-closed)
  * `backend/app/main.py` and `scripts/run_worker.py` (mailer wiring; `--stop-file`)
  * `backend/app/services/organizations.py`, `customers.py`, `identity.py` (honest
    `email_delivery`; token only without a mailer)
* Frontend: `frontend/src/api.ts`, `opsTypes.ts`, `pages/Customers.tsx`, `pages/Organization.tsx`,
  `pages/AuthPages.tsx`, and the rebuilt `frontend/dist`
* Tests: `backend/tests/api_support.py`, `test_customer_portal.py`, `test_organizations_rbac.py`,
  `test_security_hardening.py`, `test_worker_preflight.py`
* Config and docs: `.gitignore` (`.local-run/`), `.env.example` (`COURIER_DEV_OUTBOX_DIR`),
  `README.md`, `docs/development/HANDOFF.md`, `CI_AND_BROWSER_TESTING.md`,
  `PRODUCTION_READINESS.md`, `SECURITY_AUDIT.md`, `TECHNICAL_DEBT.md`, `TEST_BASELINE.md`,
  `docs/architecture/API_ARCHITECTURE.md`, `CUSTOMER_PORTAL.md`

Local only (git-ignored, never commit): `.env`, `.env.runtime.local`, `.local-run/` (logs, outbox,
backups, PID files, test evidence) and `backend/.local-object-store/`.

To publish this work, the owner can commit it on a branch and open a pull request. CI will run on
it. Nothing was committed or pushed in this work.

## 7. Known limitations of the local environment

* It is a single machine running `APP_ENV=development`: cookies are not `Secure` (plain http on
  loopback) and email stays in files.
* Distances are haversine estimates with a circuity factor, not road routing.
* Webhooks cannot be demonstrated against localhost (SSRF protection refuses private addresses).
* Demo data cannot be deleted by any script (intentional). Use a disposable database for a clean demo.
* The scripts are Windows-only (PowerShell). On Linux/macOS, run the same commands they wrap
  (`docker compose up -d postgres`, `alembic upgrade head`, `db_roles.py`, `uvicorn`, `run_worker.py`).
