# CI and Browser Testing

## Local gates (all executed in the final wave — counts in TEST_BASELINE.md)

| Gate | Command (repository root) |
|---|---|
| Backend on PostgreSQL as the restricted runtime role (authoritative) | `powershell -File scripts\run-postgres-tests.ps1` |
| Backend on SQLite (regression) | `powershell -File run-tests.ps1` |
| Frontend | `cd frontend; npm run typecheck; npm run test:unit; npm run build` |
| Browser matrix + accessibility | `powershell -File scripts\run-e2e.ps1` (`--project=chromium` to limit) |
| AI evaluation | `.venv\Scripts\python.exe scripts\evaluate_ai.py` |
| Backup/restore drill | `. .\scripts\load-dev-env.ps1; .venv\Scripts\python.exe scripts\backup_restore_drill.py --workdir <scratch dir>` |
| Dependency audit | `.venv\Scripts\python.exe -m pip_audit -r backend\requirements.lock`; `cd frontend; npm audit` |
| Routing benchmark | `.venv\Scripts\python.exe scripts\benchmark_routing.py` |

`backend/pytest.ini` already passes `-q`; use `--junitxml` for exact counts. The PostgreSQL runner: creates a disposable `mini_courier_test_*` database, migrates it as the owner, provisions `<db>_app` (NOSUPERUSER, NOBYPASSRLS, owns nothing) with a random in-process password, runs pytest with `COURIER_TEST_DATABASE_URL` = the restricted role and `COURIER_TEST_ADMIN_DATABASE_URL` = owner (only for tests that create databases), then drops the role and the database.

## Browser tests

Playwright 1.65.1; engines installed with `npx playwright install chromium firefox webkit`. `scripts/run-e2e.ps1` migrates a disposable database, provisions the restricted role, starts uvicorn as that role on 127.0.0.1:8031 with `APP_ENV=test` and `COURIER_TEST_RATE_LIMIT_MULTIPLIER=50` (test-only: many accounts are registered from one IP), runs all projects (desktop Chromium/Firefox/WebKit; Pixel 7 and iPhone 14 profiles for phone scenarios), then stops the server and drops the database and role. Specs: `wave2.spec.ts`, `phase11-15.spec.ts`, `accessibility.spec.ts` (axe). Each fails on page/console errors.

## CI

`.github/workflows/ci.yml`: **backend** (PostgreSQL 17 service → migrate → provision restricted role → full suite as that role → SQLite regression → `pip-audit` gate), **frontend** (`npm ci`, `npm audit --audit-level=high`, type check, unit tests, build), **browser** (PostgreSQL service, migrate, provision role, uvicorn as the role, install Chromium/Firefox/WebKit, full Playwright matrix, artefacts on failure).

**Status: written, never executed.** Nothing has been pushed. To run it (requires owner authorisation): commit the working tree on a branch, push to `origin` (the commercial repository — never `academic-original`), open a pull request, and read the Actions results; expect Linux path/locale differences on the first run.
