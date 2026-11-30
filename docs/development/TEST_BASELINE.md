# Test Baseline — after the remediation wave and full-system audit

Updated 2026-11-30 (zero-budget work: +19 backend tests for the development outbox, hosted-environment fail-closed and graceful worker stop). Runtime: Python 3.13.7, Node 24.22.2, PostgreSQL 17 (Docker Compose, loopback 55433), Playwright 1.65.1 (Chromium, Firefox, WebKit); Windows 11. Every number below comes from an executed run on the final code (JUnit XML or runner output).

## Executed results

| Gate | Command (repository root) | Result |
|---|---|---|
| Backend on PostgreSQL, **as the least-privilege runtime role** (authoritative) | `powershell -File scripts\run-postgres-tests.ps1` | **458 tests: 458 passed, 0 failed, 0 errors, 0 skipped**, 165 s (2026-11-30) |
| Backend on SQLite (regression) | `powershell -File run-tests.ps1` (`pytest backend/tests --basetemp=…`) | **458 collected: 430 passed, 28 skipped (PostgreSQL-only), 0 failed** (2026-11-30) |
| Frontend type check (app + tests) | `cd frontend; npm run typecheck` | pass |
| Frontend unit/component tests | `cd frontend; npm run test:unit` | **24 passed, 0 failed** (8 queue, 8 queue-recovery, 8 component/ARIA) |
| Frontend production build | `cd frontend; npm run build` | pass (initial `app.js` 222 KB) |
| Browser matrix incl. axe and role walkthrough | `powershell -File scripts\run-e2e.ps1` | **47 passed, 0 failed** (re-run 2026-11-30): Chromium 13, Firefox 13, WebKit 13, Pixel 7 4, iPhone 14 4 |
| AI evaluation (synthetic) | `.venv\Scripts\python.exe scripts\evaluate_ai.py` | gates pass |
| Backup/restore drill | `scripts\backup_restore_drill.py` | **PASSED** at `20261129_0011`: 65 tables / 172 rows, 0 mismatches, 6 SECURITY DEFINER functions, restore+verify 1.57 s |
| Dependency audits | `python -m pip_audit -r backend\requirements.lock`; `npm audit` | no known vulnerabilities / 0 vulnerabilities |
| Academic algorithms unchanged | `git diff backend/app/algorithms` | 0 lines |
| CI workflow | `.github/workflows/ci.yml` | **executed on GitHub and passed** (runs 46288372977, 46290085173, 46290120915; backend, frontend and browser jobs) |

History: takeover baseline 325 (owner role) → final wave 392 → remediation + audit 439 (PostgreSQL, restricted role).

## New tests in the remediation wave and audit (47 backend, 8 frontend unit, 2 browser specs)

| File | Tests | Covers |
|---|---:|---|
| `test_api_key_authorization.py` | 7 | route-table contract, build-time refusal, scope allow/deny, `/leave` and 11 sensitive endpoints refused, expired/revoked/cross-tenant keys, sessions unchanged, `last_used_at` |
| `test_ci_configuration.py` | 7 | `POSTGRES_PORT` guard (local 55433, CI 5432), unsafe targets refused, workflow port consistency and gates |
| `test_worker_preflight.py` | 8 | preflight pass, DB down, missing queue, prod config, heartbeat path, privileges + unsafe role (PG), worker exits 3 without claiming (PG), over-budget job not retried |
| `test_offline_sync_recovery.py` | 5 | lost response → duplicate, repeated syncs apply once, key reuse refused, revoked session → 401 → sign-in → once, other courier refused |
| `test_subscription_safeguards.py` | 7 | rejected/permitted downgrade, reduce-then-downgrade, rollover re-check + audit, rollover applies fitting downgrade, no self-reactivation, cancellation/grace keep records, concurrent changes (PG) |
| `test_migrations_final.py` | 4 | 0011 refuses existing cross-tenant references, FK enforcement + delete semantics + downgrade, downgrade guards (atomic rollback), SQLite chain |
| `test_audit_regressions.py` | 9 | webhook redirects 301-308 not followed, nested JSON → 400 (2 routes), shipment-create idempotency + metering, tracking check-character limitation documented |
| `frontend/src/offline/queue-recovery.test.ts` | 8 | error classes, 401 pause/resume with original key and time, backoff + 429, mid-flight duplicate, in-progress deferral, retryable conflicts, 422/404 conflicts, per-user isolation |
| `frontend/e2e/roles.spec.ts` | 1 (×3 engines) | admin, operations manager, dispatcher, finance manager, viewer, courier open every navigation page with no failed load / console error |
| `phase11-15.spec.ts` "Courier offline + expired session" | 1 (×5 projects) | offline action survives a revoked session, sign-in prompt, applied exactly once |

Changed tests (reviewed, intent preserved or strengthened): `test_postgresql_integration.py` uses the shared port-aware guard; the queue backoff test now advances a fake clock; the two offline browser scenarios assert the rendered run page and poll the server instead of passing vacuously after a reload; `test_commercial.py` unchanged.

## Frontend bundle (measured, `npm run build`)

| | Before (single IIFE) | After (ESM + 38 lazy chunks) |
|---|---:|---:|
| Initial JS `app.js` | 533,539 B (146,632 B gzip) | **227,340 B (70,301 B gzip)** — −57 % raw, −52 % gzip |
| Total JS (all chunks) | 533,539 B | 574,913 B (loaded on demand) |
| CSS | 52,520 B (9,561 B gzip) | 53,190 B (9,687 B gzip) |

Sizes per chunk: `frontend/bundle-report.json` (generated, git-ignored). Runtime performance (LCP/INP on devices) was **not** measured.

## Suite composition at the end of the final wave (392 of the current 439 backend tests)

New in this wave: `test_rls` 12, `test_security_hardening` 13, `test_worker_reliability` 3, `test_insights` 22, `test_integrations` 7, `test_commercial` 10 (67 new). Existing files: algorithms/pipeline/legacy API 128, database foundation 10, PG integration 2, auth 19, RBAC 17, shipments 24, fleet/dispatch 14, tenant isolation 8, Wave 1 migrations 3, routing engine 23, route planning 14, delivery operations 14, customer portal 10, pricing 7, finance 14, periods 7, analytics 7, end-to-end 2, Wave 2 migrations 2 (now also downgrading 0010 → 0009).

Changed existing tests (all reviewed, intent preserved): direct-database assertions now bind the owning tenant before touching rows (RLS); migration tests create databases with the owner URL; the flaky tracking-number tamper test (~9 % failure, pre-existing) now tampers an odd-weight position; the Wave 2 browser helpers moved to `e2e/helpers.ts`.

PostgreSQL-only tests (21 skipped on SQLite): Wave 1 concurrency (2), PG integration (2), Wave 1/2 PG migrations (2), concurrent plan acceptance, plan immutability, concurrent courier actions, invoice immutability, concurrent invoice numbering, 9 RLS tests, concurrent rate limiter.

## Browser scenarios

`wave2.spec.ts` (4, Wave 1/2 regressions), `phase11-15.spec.ts` (5: shell keyboard/skip link/filter/tabs; mobile drawer + no horizontal overflow; courier offline queue → reload → idempotent sync; AI questions + audit; plan & usage + API key), `accessibility.spec.ts` (2: axe WCAG 2.1 A/AA on 13 screens, fails on serious/critical). Each fails on page or console errors. WebKit limitation recorded as a test annotation: Tab-to-link order is not automatable on Windows WebKit.

## Not covered

Load/performance tests beyond the routing benchmark; device performance (Lighthouse/INP); real SMTP, object storage, payment, map or AI providers (none connected; adapters tested with fakes); multi-instance deployment; service-worker offline shell (not registered under automation); screen-reader testing; Python 3.12; CI on Linux (never run).

## Regression gate

All 439 must pass on PostgreSQL as the restricted role; 47 browser tests; 24 frontend unit tests; AI evaluation gates; new tenant tables need RLS + cross-tenant tests (enforced by `test_every_tenant_table_is_covered_by_rls_or_explicitly_exempt`).
