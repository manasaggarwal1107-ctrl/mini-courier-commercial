# Zero-budget readiness report

Date: 2026-11-30. Budget: ₹0. Scope: make the merged commercial application demonstrable locally at
zero cost, verify it, and document what free-tier hosting would and would not cover. Nothing was
committed, pushed, deployed or provisioned in this work, and production was not accessed.

**Bottom line:** the complete product runs locally at zero cost. That covers the API, frontend, worker,
PostgreSQL with RLS under a restricted role, email via a local outbox, and file storage on disk, and
it has a verified, idempotent synthetic demo. It is **not** production-ready, and no free tier changes
that: a public commercial launch still needs a production database, secrets, a real mail provider,
object storage and the owner's legal and commercial decisions.

## 1. Repository and release status (verified)

| Item | Verified value | How |
|---|---|---|
| Release commit | `98fd359` "Mini Courier Commercial: multi-tenant SaaS platform (release candidate)" | `git log` |
| Merge into `main` | PR #1, merge commit `f1fbc59` (parents `3809db0` + `98fd359`), 2026-11-29 23:01:57 IST, by the owner | `git log origin/main`, parents checked |
| `origin/main` tree | identical to `98fd359` (`67f211bd…`) | `git rev-parse …^{tree}` |
| GitHub Actions | 3 runs, all **success** (backend, frontend, browser jobs): 46288372977 (push, release branch), 46290085173 (PR #1), 46290120915 (push, `main` @ `f1fbc59`) | public GitHub REST API |
| Local branch | `release/commercial-v1-candidate` @ `98fd359` (same tree as `origin/main`); local `main` is behind `origin/main` by 2 and was deliberately not fast-forwarded (no merges in this work) | `git branch -vv` |
| Alembic head | `20261129_0011` (single head); dev DB at head | `alembic heads`, `scripts/local_env.py check-head` |
| Remotes | `origin` = commercial repo; `academic-original` = DAA-CAPSTONE, **never pushed or modified** | `git remote -v` |
| Production (Vercel) | the merge auto-deployed `main` to production at 2026-11-29 23:02 IST; it returns **HTTP 500 `FUNCTION_INVOCATION_FAILED`** (observed read-only on 2026-11-29, not re-checked here because this work touches no production system) | `vercel ls`, `curl` (2026-11-29) |

Stale statements that said CI had never run, that `main` was unchanged or that nothing was merged
were corrected in `README.md`, `HANDOFF.md`, `CI_AND_BROWSER_TESTING.md`,
`PRODUCTION_READINESS.md`, `SECURITY_AUDIT.md`, `TECHNICAL_DEBT.md` and `TEST_BASELINE.md`.
Historical wave reports were left unchanged.

## 2. Interrupted-session recovery

The two background tasks from the interrupted session, `braza8t3p` and `bzg248jrz`, were
**read-only GitHub Actions monitors** (`curl` polling of the public API). Their output files show:

* `braza8t3p`: last seen "backend success, browser in progress", then killed by the shutdown.
* `bzg248jrz`: no output, then killed.
* The follow-up monitor `by904nt6z` recorded `run: completed success`.

They changed no files and no database state. The dev database matched the earlier baseline exactly:
revision `20261129_0011`, constraint checksum `affd0148566a3d7dc3fd9bd0e4a3351b`, 6 users, 5 orgs,
5 shipments, 24 parcels, 13 locations, 451 constraints and 50 policies. Nothing was re-run blindly.
The six `scripts/local-*.ps1` files from that session were untracked, had never been executed (the
`courier_app` role did not exist), and were reviewed and rewritten (section 4).

## 3. Current architecture (unchanged; nothing replaced)

```
browser (React 19 SPA + PWA service worker, served from frontend/dist by the API process)
   │  same-origin cookies (HttpOnly access/refresh, CSRF token, Origin check)
   ▼
Starlette API (backend/app, uvicorn) ── APP_ENV=development locally
   │  connects as courier_app: NOSUPERUSER, NOBYPASSRLS, owns nothing, DML only
   │  every request: one transaction, set_config('app.organization_id', …, true) → RLS
   ▼
PostgreSQL 17 (Docker Compose, 127.0.0.1:55433, named volume courier_postgres_data)
   ▲  owner role: Alembic migrations, db_roles.py, platform_admin.py only
   │
worker (scripts/run_worker.py, same restricted role) ← supervised by worker-supervisor.ps1
   └─ jobs: status notifications → development outbox (.eml files); webhooks → public HTTPS only
local disk: backend/.local-object-store (proof-of-delivery), .local-run (logs, outbox, backups, PIDs)
```

The routing algorithms under `backend/app/algorithms` are unchanged from the academic project
(`git diff` shows 0 lines). The AI assistant is rule-based (`COURIER_AI_PROVIDER=rules`) and makes
no external calls.

## 4. Local environment: what changed and how it was verified

| Script | Purpose | Verified |
|---|---|---|
| `scripts/local-common.ps1` | Shared helpers: env loading without printing, local secrets, PID files with process-start-time identity, graceful stop | through all scripts below |
| `scripts/local-migrate.ps1` | **Explicit** owner-role migration: backup → verify archive → `alembic upgrade head` → provision `courier_app` | ran on the dev DB: 650-entry backup verified; already at head (no schema change); role created |
| `scripts/local-up.ps1` | Start PostgreSQL, refuse unless at head and RLS enforced, start API and supervised worker as `courier_app`, wait for readiness, clean up on failure | started in 6 s; ready; a repeat run reports "Already running" |
| `scripts/worker-supervisor.ps1` | Restart with back-off; stop on exit codes 2/3; graceful stop through a stop file | crash (worker force-killed) → restarted after 5 s; `APP_ENV=bogus` → "refused exit=2", supervisor exited 2, no loop |
| `scripts/local-status.ps1` | Processes, live/ready, worker heartbeat, schema, role, outbox; exit 0 when healthy | "Overall: healthy", exit 0 |
| `scripts/local-down.ps1` | Graceful worker stop, end the server tree, never touch volumes | "worker stopped gracefully"; port closed; running it twice is harmless |
| `scripts/local-demo.ps1` + `scripts/local_demo.py` | Synthetic idempotent demo through the HTTP API | section 5 |
| `scripts/local_env.py` | `check-head`, `runtime-url` (refuses to print to a terminal), `port-free` | used by the scripts above |

Defects found in the interrupted-session drafts and fixed:

* **Windows PowerShell 5.1 incompatibilities:** `RandomNumberGenerator::Fill` is not available in
  5.1; `2>$null` on native commands is terminating under `Stop`; inner double quotes were not
  escaped for native commands; `Start-Process` exit codes were unreliable without a cached handle.
* **No graceful worker stop on Windows:** there is no SIGTERM, and `Stop-Process` kills outright, so
  running jobs waited 15 minutes for reclaim. Fixed with a new `--stop-file` option on
  `run_worker.py`, tested on PostgreSQL.
* **PID reuse:** PID files were trusted blindly. Tested: stale PID files that point at an unrelated
  live process (`explorer.exe`) are discarded, and that process is not touched.
* **Half-running stack:** with the server up and the supervisor dead, `local-up` reported "running".
  Tested: it now stops the remains and restarts cleanly.
* **Inherited output handles:** background processes started with `Start-Process` redirection
  inherited the caller's output handles, so `local-up.ps1 | Tee-Object` never returned. Fixed by
  starting without redirection (the server logs through `cmd`); a piped start was tested and returns.
* **Backup quoting:** the backup used `cmd` redirection with fragile quoting. It now runs
  `pg_dump -Fc` inside the container, checks with `pg_restore --list`, and copies out with
  `docker compose cp`.
* **Port conflict:** tested; `local-up` refuses with a clear message and leaves nothing running.

Data preservation (dev DB, owner-role read-only checks before and after every step): the
pre-existing rows are unchanged. Non-demo counts stayed at 6 users, 5 orgs, 6 memberships,
5 shipments, 24 parcels, 13 locations, 5 couriers, 4 vehicles and 3 dispatches. The constraint
checksum is unchanged (`affd0148…`), the schema revision is unchanged, and the volume was never
recreated.

## 5. Synthetic demonstration (verified)

`scripts/local_demo.py` covers all 15 required areas through the real API. See
[`LOCAL_DEMONSTRATION_GUIDE.md`](LOCAL_DEMONSTRATION_GUIDE.md) for the accounts and walkthrough.

| Verification | Result |
|---|---|
| Clean disposable database (`mini_courier_test_demo_*`: migrated from empty, own runtime role, server on port 8047, worker) | 3 runs, exit 0 each; **identical row counts after runs 1, 2 and 3** (idempotent); 6 background jobs `succeeded`; 16 outbox messages; worker exited 0 through its stop file; database and role dropped afterwards; dev DB unchanged |
| Dev database, through `local-demo.ps1` against `local-up.ps1` | run 1 created the demo; run 2 created **nothing** (0 create steps; identical counts and pre-existing-row checksum) |
| RBAC probes | viewer write 403; courier → invoices 403; customer → staff API 404; anonymous → `/api/v1/state` 401 |
| Platform administration | granted with `platform_admin.py` (owner role, loopback only); overview and organization list OK |
| Finance | invoice INV-2026-00001 (784.70 INR from real charges); manual payment of 392.35 → `partially_paid` |
| Route optimisation | method `insertion+local_search`, 2 shipments, 13.2 km (haversine estimate, labelled as such) |

Safety: the seed refuses non-loopback targets and an unready server; it uses only the
`demo.mini-courier.test` domain and "(synthetic)" names; it never prints passwords, tokens or cookies.

## 6. Email without SMTP (development)

| Requirement | Implementation | Evidence |
|---|---|---|
| Never claim "sent" falsely | `email_delivery` is `sent` (SMTP accepted), `dev_outbox` (written locally), `failed` or `not_configured` | `test_dev_outbox.py` |
| Never expose invitation tokens in normal responses | **Changed:** the one-time `accept_path` is returned only when the server has no mailer at all. It was previously returned even when the email was sent. Production refuses to start without SMTP, so production never returns it | `test_dev_outbox.py`, `test_organizations_rbac.py` |
| Never log secrets | bodies and tokens never logged; a test asserts both tokens are absent from all log records | `test_dev_outbox.py` |
| Safe local inspection | `COURIER_DEV_OUTBOX_DIR` writes `.eml` files (readable 8-bit UTF-8, marked "development outbox - not delivered"); **refused unless `APP_ENV=development`** | `test_outbox_is_refused_outside_development` (test, preview, production) |
| Workflows | invitations (staff and portal), password reset, email verification and status notifications (worker) all work end to end through the outbox | reset flow test; demo: 6 notification jobs succeeded |

The frontend shows honest messages for each state ("written to the local development outbox (not
sent)"), and the copy-link box appears only when a link was actually returned.

## 7. Security review

Scope: authentication, multi-tenancy, API security, files/data, legacy exposure and configuration.
This was a focused review of code and tests, not an external penetration test.

### Fixed in this work (tested locally)

| Severity | Finding | Fix | Test |
|---|---|---|---|
| **High (latent)** | `APP_ENV` defaulted to `development` and the Vercel project sets no `APP_ENV`. Adding only a database URL would have served public traffic with **non-Secure cookies, an ephemeral signing key and no fail-closed production checks** | When `VERCEL_ENV` is `production`/`preview` and `APP_ENV` is unset, the environment is taken from it; explicit `development`/`test` on a hosted deployment is refused; `vercel dev` (`VERCEL_ENV=development`) is unaffected | `test_hosted_environment.py` (9 tests) |
| Medium | Invitation one-time tokens were returned in the API response even after the email was sent (acceptance is email-bound, so not exploitable on its own) | returned only when no mailer exists; `failed` delivery is reported without a token | `test_dev_outbox.py` |
| Low | Windows worker shutdown was a hard kill, leaving claimed jobs stuck for up to 15 min | `--stop-file` graceful stop | `test_worker_stops_gracefully_when_the_stop_file_appears` |

### Reviewed and holding (existing controls and tests; no change needed)

* **Authentication:**
  * Argon2 password hashing (reduced cost only in `APP_ENV=test`).
  * Access tokens are short-lived and carry a `kid`, with rotation through
    `COURIER_AUTH_SECRET_PREVIOUS`.
  * Refresh-token rotation with reuse detection, server-side session revocation, and password change
    revokes other sessions.
  * Reset and verification tokens are single-use and expiring; only their SHA-256 hashes are stored.
  * Invitations are email-bound, single-use and expire after 7 days; verified email is required in
    preview/production.
  * Covered by `test_auth.py` and `test_security_hardening.py`.
* **Multi-tenancy:**
  * Organization context from the authenticated membership; repository scoping.
  * Composite tenant foreign keys (migration 0011).
  * PostgreSQL RLS on 50/50 tenant tables, enforced under `courier_app`.
  * Cross-tenant probes return 404 (`test_end_to_end.py` workflow D, 9 RLS tests on PostgreSQL).
* **API:**
  * Fail-closed route contract for API keys (`RouteDeclarationError`); rate limits shared through
    PostgreSQL.
  * Strict Pydantic models (extra fields refused); idempotency keys on money and courier actions.
  * CSRF token plus Origin check on cookie-authenticated writes.
  * Webhooks: HMAC-signed, with redirects refused and every resolved address required to be
    `is_global`.
  * Errors return codes without internals.
* **Files and data:**
  * Proof-of-delivery files: PNG/JPEG only, at most 700 KB.
  * Object keys are validated and resolved paths must stay inside the storage root, which blocks
    path traversal.
  * Logs pass a redacting JSON formatter. It masks values under sensitive keys (password, token,
    secret, authorization, cookie, api key, signature, credential) as well as JWTs, bearer tokens,
    API keys and webhook secrets. It does **not** pattern-match database URLs, so code must keep
    never logging them, as it does today (scripts print only role and enforcement facts).
  * Public tracking exposes status and milestones without recipient or courier names (asserted in
    `test_end_to_end.py`).
  * `audit_events` and `shipment_events` are append-only, enforced by `BEFORE UPDATE OR DELETE`
    database triggers.

### Legacy `/api/state` exposure

* **Implementation** (pre-commercial code at `3809db0`, still what the old Vercel deployment ran):
  `Route("/api/state", get_state)` returned all parcels, the graph and settings from a JSON file
  store (`COURIER_DATA_DIR`, i.e. `/tmp` on Vercel) **with no authentication**. Reset, import and
  CRUD routes had no authentication either.
* **In the current commercial code:** the legacy routes still exist for the planner page, but each
  requires an authenticated organization member and is tenant-scoped, with writes requiring CSRF.
  Verified anonymously on a fresh database: `/api/state`, `/api/v1/state`, `/api/parcels`,
  `/api/dashboard`, `/api/reset`, `/api/export/parcels.csv` and `/api/optimise` all return
  **401**. `test_database_foundation.py` asserts this too.
* **Why the post-merge production deployment returns 500:** the only production variable is
  `COURIER_DATA_DIR`. With no `COURIER_DATABASE_URL`, application start-up raises
  ("COURIER_DATABASE_URL is required"), so every request fails before reaching any route. This is
  fail-closed; no data is served. The 500 also means the old anonymous `/api/state` is no longer
  publicly served (observed 2026-11-29).
* **Owner actions before any future deployment:** see FINAL_HANDOFF section "Production blockers".
  In short: provision PostgreSQL with separate owner and runtime roles; set `APP_ENV=production`,
  `COURIER_AUTH_SECRET`, `COURIER_PUBLIC_BASE_URL`, `COURIER_WEBHOOK_SIGNING_KEY`, SMTP and S3;
  migrate explicitly; check the role; then promote. Meanwhile the owner may choose to roll the
  Vercel project back to the previous deployment or pause it. That decision is the owner's; nothing
  was changed here.

### Open (documented, not fixed: need infrastructure or owner decisions)

* DNS rebinding between the webhook address check and the connection: needs an egress proxy or IP
  pinning.
* Runtime role has DML on all tables: tighten per-table grants before launch.
* Storage plan limits are not enforced.
* MFA not implemented; data-retention policy undecided.
* The older migrations' downgrade paths drop routing data (development rollback only).

## 8. Feature classification at ₹0

| Feature | Status at ₹0 |
|---|---|
| Accounts, sessions, organizations, RBAC, invitations | **Fully functional locally** (invitations via the outbox) |
| Shipments, parcels, pricing, tax, customers | **Fully functional locally** |
| Fleet, dispatch, route optimisation (academic algorithms + heuristics) | **Fully functional locally**; road distances are **haversine estimates** (labelled); a road-routing/maps API is **not implemented** |
| Courier app, proof of delivery, offline queue (PWA) | **Fully functional locally** (files on local disk) |
| Public tracking, customer portal | **Fully functional locally** |
| Invoices, credit notes, PDF, manual payments, refunds, exports (CSV) | **Fully functional locally** |
| Analytics, live operations board | **Fully functional locally** |
| AI assistant (rules, audited, human-approved) | **Fully functional locally**; a live model provider is **not implemented** (owner decision) |
| Background worker (notifications, webhooks) | **Fully functional locally** |
| Email (invites, reset, verification, notifications) | **Safely simulated locally** (dev outbox); real delivery **requires an external provider** |
| Proof-of-delivery storage | local disk works; production needs **S3-compatible object storage (external)**; adapter not tested against a live bucket |
| Outbound webhooks | **requires an external receiver**: private/loopback targets are refused by design (SSRF protection), so they cannot be demonstrated against localhost |
| Subscription billing / card payments | **Safely simulated** (signed sandbox events; never moves money); a live payment provider is **not implemented** and needs **owner and legal decisions** |
| SMS notifications | **Not implemented** |
| Accounting integration | **Not implemented** (CSV exports only) |
| Plans and prices, terms, privacy policy, retention, commercial use of capstone-derived code | **Owner or legal decision** |

## 9. Free-tier hosting comparison (research only; nothing provisioned)

Researched 2026-11-30 from provider documentation and recent secondary sources. Free tiers change
without notice and none should be treated as permanent; verify on the provider's pricing page
before relying on any figure. Where sources conflicted, this table says so.

| Need | Option | Free quota (as published) | Card? | Inactivity / suspension | Persistent worker | Data retention / risk | Commercial SaaS? |
|---|---|---|---|---|---|---|---|
| Frontend | (none needed) | the SPA is served by the API process (same origin is required by the cookie/CSRF design) | | | | | separate static hosting would need CORS/cookie redesign, **not recommended** |
| Frontend/backend | **Vercel Hobby** | generous, but | no | | no long-running worker on Hobby | | **No: Hobby is restricted to non-commercial personal use**; commercial use requires Pro (paid). The current project is on this platform |
| Backend | **Render Free web service** | 750 instance-hours/month per workspace | not for free services (verify) | spins down after 15 min idle; ~1 min cold start | free tier has no background workers | ephemeral filesystem (uploads lost on restart) | demo/prototype only |
| Backend | **Koyeb Free** | 1 instance, 512 MB, 0.1 vCPU | sources conflict (one 2026 report says a card hold is now required) | scales to zero after 1 h idle (not configurable) | no | small; acquired by Mistral AI (Feb 2026) | demo only; verify terms |
| Backend | **Fly.io** | allowances have been restructured | **card required** for most accounts | | possible, but billed beyond the allowance; **no hard spending cap** | | risk of charges: not ₹0-safe |
| Backend (VM) | **Oracle Cloud Always Free (Ampere A1)** | docs say 4 OCPU / 24 GB; a July 2026 report says 2 OCPU / 12 GB; **conflicting** | card required for sign-up (verify) | idle instances (<20 % CPU at the 95th percentile over 7 days) **reclaimed and deleted** | yes (a full VM can run API, worker and PostgreSQL) | self-managed backups and security patching | technically possible; operational burden and reclamation risk |
| PostgreSQL | **Neon Free** | per project: 100 CU-hours/month, 1 GB storage; scale to zero after 5 min | no | compute suspended at limits until next month | n/a | branching and point-in-time history limited | prototype; 1 GB is small |
| PostgreSQL | **Supabase Free** | 500 MB database, 2 active projects | no | **paused after ~1 week of low activity** (manual resume) | n/a | | prototype only |
| PostgreSQL | **Render Free Postgres** | 1 GB | | **expires 30 days after creation; deleted after a 14-day grace period**; no backups | n/a | **data loss** | **not suitable** |
| Object storage | **Cloudflare R2** | 10 GB-month, 1 M Class A and 10 M Class B ops/month, free egress | yes (to enable R2) | | n/a | billed beyond the free tier | suitable technically; S3-compatible (fits the existing adapter, untested) |
| Email | **Brevo Free** | 300 emails/day | no (verify) | | n/a | sender-domain verification needed | small scale |
| Email | **Resend Free** | 3,000/month, 100/day, 1 domain | no (verify) | | n/a | | small scale |
| Monitoring | **UptimeRobot Free** | 5-min checks, up to 50 monitors | no | | | sources conflict on commercial use; check the current ToS | basic uptime only |
| Monitoring | **Sentry Developer** | 5,000 errors/month, 1 user | no | | | email alerts only | single developer |
| Static (if ever split) | **Cloudflare Pages Free** | published build limits vary between page versions (500 or 100 builds/month); 20,000 files | no | | | | static only |

Conclusions for a ₹0 budget:

1. **Local operation is the authoritative ₹0 environment.** It is complete and verified.
2. A ₹0 *public demo* would combine Neon or Supabase (prototype database) with a free container
   host. Every such host either sleeps, lacks a persistent worker, has an ephemeral filesystem, or
   needs a card with possible overage charges. None is suitable for a commercial SaaS, and Vercel
   Hobby explicitly prohibits commercial use.
3. **Render free Postgres must not be used** (deleted after 30 + 14 days).
4. Any free tier that requires a card can incur charges. A card was not added and should not be
   without the owner's explicit decision.

Sources:
* [Render: Deploy for Free](https://render.com/docs/free)
* [Neon plans and limits](https://neon.com/docs/introduction/plans)
* [Neon free-plan FAQ](https://neon.com/faqs/free-plan-limits-and-quotas)
* [Supabase pricing](https://supabase.com/pricing.md)
* [Supabase project pausing](https://supabase.com/docs/guides/platform/free-project-pausing.md)
* [Cloudflare R2 pricing](https://developers.cloudflare.com/r2/pricing)
* [Brevo free SMTP](https://www.brevo.com/free-smtp-server)
* [Brevo vs Resend](https://www.brevo.com/resend/)
* [Vercel fair use guidelines](https://vercel.com/docs/limits/fair-use-guidelines)
* [Vercel Hobby plan](https://vercel.com/docs/plans/hobby)
* [Koyeb scale to zero](https://www.koyeb.com/docs/run-and-scale/scale-to-zero)
* [Koyeb instances](https://www.koyeb.com/docs/reference/instances)
* [Fly.io credit cards](https://fly.io/docs/about/credit-cards/)
* [Oracle Always Free resources](https://docs.oracle.com/iaas/Content/FreeTier/resourceref.htm)
* [InfoQ: Oracle free tier limits (2026)](https://infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)
* [UptimeRobot free plan](https://help.uptimerobot.com/en/articles/11604710-who-should-use-uptimerobot-s-free-plan)
* [Sentry pricing](https://sentry.io/pricing/)
* [Cloudflare Pages limits](https://developers.cloudflare.com/pages/platform/limits)

## 10. Test results (executed on the final code)

All on Windows 11, Python 3.13.7, PostgreSQL 17 (Docker), 2026-11-30, after the last code change.
Every test database was disposable; the dev database was never used by a test.

| Suite | Command | Exit | Result |
|---|---|---|---|
| Backend, PostgreSQL, **as the restricted runtime role** (auth, tenancy, 9 RLS tests, migrations, worker, API keys, finance, subscriptions, webhooks, dev outbox, hosted environment) | `scripts\run-postgres-tests.ps1` | 0 | **458 passed**, 0 failed, 0 skipped (165 s) |
| Backend, SQLite regression | `run-tests.ps1` | 0 | **458 collected: 430 passed, 28 skipped** (PostgreSQL-only), 0 failed |
| Frontend type check | `npm run typecheck` | 0 | pass |
| Frontend unit tests | `npm run test:unit` | 0 | **24 passed**, 0 failed |
| Frontend production build | `npm run build` | 0 | built (app.js 222 KB, app.css 52 KB); `frontend/dist` rebuilt from the final source |
| Browser matrix incl. axe accessibility checks, role walkthrough, expired-session and offline recovery | `scripts\run-e2e.ps1` | 0 | **47 passed** (6.9 min): Chromium 13, Firefox 13, WebKit 13, mobile Chrome (Pixel 7) 4, mobile Safari (iPhone 14) 4 |
| Migration graph | `alembic heads` / `check-head` | 0 | single head `20261129_0011`; fresh-database upgrade/downgrade covered by `test_migrations_final.py` (in the PostgreSQL run) |
| Backup and restore | `scripts\backup_restore_drill.py` | 0 | **PASSED**: 65 tables, 172 rows, 0 mismatches, 50 RLS tables, login 200 after restore; restore+verify 1.74 s (report kept in `.local-run\evidence`; no schema change, so the committed drill report was not rewritten) |
| Runtime role | `db_roles.py check` | 0 | `courier_app`: superuser=False, bypassrls=False, owns nothing, RLS 50/50, enforced=True |
| Health and readiness | `local-status.ps1` | 0 | live 200, ready 200, heartbeat healthy, "Overall: healthy" |
| AI evaluation | `scripts\evaluate_ai.py` | 0 | pass |
| Dependency audits | `pip-audit -r backend/requirements.lock`; `npm audit --audit-level=high` | 0 / 0 | no known vulnerabilities / 0 vulnerabilities |
| Academic algorithms | `git diff 3809db0 -- backend/app/algorithms` | | 0 lines |
| Local scripts | sections 4–5 | 0 | all scenarios passed; a final up → status → demo → down cycle on the final code created nothing new and left the dev database identical |

Not executed: the GitHub Actions workflow on this uncommitted work (nothing was pushed), the Python
3.12 runtime, load testing and any live external provider.

## 11. Remaining blockers

1. **Production infrastructure** (owner decision and budget): PostgreSQL with owner and runtime
   roles, secrets, SMTP and S3. Without these, production stays fail-closed (HTTP 500).
2. **The production Vercel deployment currently errors.** The owner should decide whether to roll
   back or pause it until production is configured. Nothing was changed here.
3. **Legal and commercial:** licensing and provenance of capstone-derived code (no LICENSE file),
   prices, terms, privacy policy, retention, MFA requirement.
4. **Not implemented:** live payment provider, SMS, maps/road routing, accounting integration, live
   AI provider.
5. **Security follow-ups before launch:** webhook DNS rebinding (egress proxy), per-table runtime
   grants, storage limits.

## 12. Recommended next implementation task

Once the owner has chosen a production database and mail provider: **a production-readiness
rehearsal on a preview environment.** Provision the database with owner and runtime roles, set the
secrets, run `alembic upgrade head` explicitly, run `db_roles.py check`, deploy as
`APP_ENV=preview`, and run the Playwright smoke and role specs against it. Until then, the local
environment in this report is the supported way to demonstrate the product.
