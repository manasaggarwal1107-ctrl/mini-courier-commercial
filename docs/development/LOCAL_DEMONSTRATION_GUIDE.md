# Local demonstration guide (zero cost)

Run the complete Mini Courier Commercial product on one Windows machine with **no paid service and
no external account**: React frontend, Starlette/Python API, PostgreSQL 17 with row-level security
under a least-privilege role, the background worker, local file storage, a local email outbox, the
rule-based AI assistant and the original route-optimisation algorithms.

Nothing in this guide contacts a hosted provider. Verified end to end on 2026-11-30; evidence is in
[`ZERO_BUDGET_READINESS_REPORT.md`](ZERO_BUDGET_READINESS_REPORT.md).

> This is a demonstration environment, not production. It runs `APP_ENV=development`, keeps email in
> local files, and stores proof-of-delivery files on disk.

## 1. Prerequisites (one time)

| Need | Why | Check |
|---|---|---|
| Windows 10/11 with Windows PowerShell 5.1 (built in) or PowerShell 7 | the scripts | `powershell -Command $PSVersionTable.PSVersion` |
| Docker Desktop (running) | PostgreSQL 17 container | `docker version` |
| Python 3.12, 3.13 or 3.14 | API and worker | `py -3.13 --version` |
| Node.js 22+ | only to rebuild the frontend (a built `frontend/dist` is committed) | `node --version` |

```powershell
cd C:\Users\User\mini-courier-commercial
Copy-Item .env.example .env          # only if .env does not exist yet; then set local-only passwords in it
py -3.13 -m venv .venv               # only if .venv does not exist yet
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.lock
```

`.env` holds the **owner** (migration) database credentials. It is git-ignored; never commit or share it.

## 2. Prepare the database (first time, and after pulling new migrations)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-migrate.ps1
```

This is the **only** command that changes the schema, and it never runs automatically. It:

1. starts the PostgreSQL container on the existing named volume (`courier_postgres_data`; data kept);
2. writes a `pg_dump` safety backup to `.local-run\backups\` and checks it is a readable archive,
   aborting if it is not;
3. runs `alembic upgrade head` as the owner role (a no-op when already at head);
4. creates or updates the runtime role `courier_app` (NOSUPERUSER, NOBYPASSRLS, owns nothing, DML
   only) and re-applies its grants.

It also generates `.env.runtime.local` on first use, with a random runtime-role password, a stable
auth secret and a webhook signing key. That file is git-ignored and its values are never printed.

Run it again whenever `local-up.ps1` reports that the schema is not at the migration head. Stop the
app first (`local-down.ps1`); the script refuses to migrate under a running app.

## 3. Start, check and stop

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-up.ps1      # start (add -Rebuild to rebuild the frontend)
powershell -ExecutionPolicy Bypass -File scripts\local-status.ps1  # health; exit code 0 = healthy
powershell -ExecutionPolicy Bypass -File scripts\local-down.ps1    # stop app + worker (data kept)
powershell -ExecutionPolicy Bypass -File scripts\local-down.ps1 -StopDatabase   # also stop the container (volume kept)
```

Open **http://127.0.0.1:8000** (set `COURIER_LOCAL_PORT` to use another port).

What `local-up.ps1` guarantees:

* It refuses to start unless the schema is exactly at the migration head; it never migrates.
* It refuses to start unless the runtime role really enforces RLS
  (`db_roles.py check` → `enforced=True`, 50/50 tenant tables).
* The API and worker connect as `courier_app`. The owner role is used only by `local-migrate.ps1`
  and the platform-admin grant in `local-demo.ps1`.
* The worker runs under `scripts\worker-supervisor.ps1`:
  * After a crash it restarts with back-off (5, 10, 20 … 60 s).
  * After a configuration or preflight error (exit codes 2 and 3) it stops and records why in
    `.local-run\worker.status`, instead of hot-looping.
* Real email is never sent. `COURIER_SMTP_HOST` is cleared, and every message is written to
  `.local-run\outbox\*.eml` (open the files in any mail client or text editor).
* It waits for `/api/v1/health/ready`. If any step fails it stops whatever it started.
* Re-running it while healthy just reports "Already running". After a crash or an interrupted start,
  it cleans up stale PID files and orphaned processes, then starts cleanly.

What `local-down.ps1` guarantees:

* The worker stops **gracefully** through a stop file (Windows has no SIGTERM): its current job
  finishes and claimed jobs are released.
* The server process tree is then ended. Requests are single transactions, so PostgreSQL rolls back
  anything in flight.
* PID files store the process start time, so a recycled PID belonging to another program is never
  touched.
* It never runs `docker compose down -v` and never removes a volume. Running it twice is harmless.

Health endpoints: `GET /api/v1/health/live` (process up) and `GET /api/v1/health/ready` (database
reachable, schema at head). Logs: `.local-run\logs\server.log` and `worker.log` (JSON, secrets
redacted). The previous run's logs are kept as `*.previous`.

## 4. Load the synthetic demo

With the app running:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\local-demo.ps1
```

It drives the real HTTP API, so authentication, CSRF, RBAC, plan limits and RLS all apply. It only
adds its own clearly labelled records. Existing users and organizations are never changed or deleted.
It is **idempotent**: every record is looked up before it is created, and payments and portal requests
carry fixed idempotency keys. Running it again creates nothing (verified: identical row counts and
checksums).

**Demo accounts** (synthetic; `.test` is a reserved domain that cannot receive mail):

| Account | Role | What to show |
|---|---|---|
| `owner@demo.mini-courier.test` | Organization owner | everything: members, billing, analytics, subscription |
| `dispatcher@demo.mini-courier.test` | Dispatcher | shipments, fleet, dispatch, route planning, live board |
| `courier@demo.mini-courier.test` | Courier | **My runs** (`#/my-runs`), offline-capable courier actions |
| `viewer@demo.mini-courier.test` | Viewer | read-only access (writes are refused with 403) |
| `customer@demo.mini-courier.test` | Customer portal admin of "Demo Retail (synthetic)" | portal shipments, requests, invoices |
| `platform@demo.mini-courier.test` | Platform operator (granted with `scripts\platform_admin.py`) | platform overview, organizations |

**Demo password (local demo only):** `demo-only local password 2026`. To use your own, set
`$env:COURIER_DEMO_PASSWORD` **before the first seed**. These accounts exist only in your local
database; never reuse this password anywhere.

**What the seed creates and demonstrates**, all inside "Demo Swift Couriers (synthetic)":

| # | Area | Seeded / exercised |
|---|---|---|
| 1 | Organization creation | the organization, on the trial plan |
| 2 | Authentication | six accounts registered and signed in (cookie session + CSRF) |
| 3 | Membership and roles | dispatcher, courier and viewer invited by email (dev outbox) and accepted |
| 4 | Shipments | DEMO-001 … DEMO-005, priced from the "Demo express" rate card with GST 18 % (demo) |
| 5 | Parcels | one parcel each; DEMO-005 gets a second parcel added afterwards |
| 6 | Fleet | couriers "Demo Courier Ravi" (linked to the courier login) and "Demo Courier Meena", vans `DL01 DEMO 1/2`, depot "Demo Central Hub" |
| 7 | Dispatch and route optimisation | run 1 (DEMO-001/002) optimised and accepted; run 2 (DEMO-003/004) planned for tomorrow |
| 8 | Delivery updates | the courier starts the run, arrives, picks up and delivers with proof of delivery, then returns to depot |
| 9 | Customer tracking | public tracking for DEMO-001 (no login; no recipient or courier names) |
| 10 | Customer portal | the customer sees its shipments; a portal shipment request (DEMO-PORTAL-1) awaits staff approval |
| 11 | Finance | invoice INV-…-00001 issued from real charges; a manual bank-transfer payment for half (status `partially_paid`) |
| 12 | Analytics | operations KPIs (2 delivered today, 100 % success), finance summary, live board |
| 13 | Permissions | viewer write → 403, courier → invoices 403, customer → staff API 404, anonymous → planner state 401 |
| 14 | Background jobs | the worker sends the status-notification jobs; the emails land in `.local-run\outbox` |
| 15 | Platform administration | the platform operator sees the platform overview and organization list |

A summary without secrets is written to `.local-run\demo-report.json`.

### A suggested 10-minute walkthrough

The data and API flows behind every step were verified by the seed run. The click path itself is a
suggestion: these individual screens were not re-checked in a browser for this guide, though the
Playwright suite covers the same pages for each role.

1. Sign in as **owner** → **Live operations** and **Analytics** (delivered today, revenue billed and collected).
2. **Shipments** → open DEMO-005 (two parcels), then DEMO-001 (timeline with dispatch context and proof of delivery).
3. **Dispatch** → tomorrow's run for DEMO-003/004 and its optimised stop sequence.
4. **Billing** → invoice INV-…-00001, partially paid → record the remaining payment manually.
5. Open **Track** (`#/track/<tracking number of DEMO-001>`) in a private window: public tracking without a login.
6. Sign in as **customer** → portal (`#/portal`) shipments and invoices. Then, as **owner** or **dispatcher**, find the requested shipment DEMO-PORTAL-1 in **Shipments** and accept it.
7. Sign in as **courier** in a phone-sized window → **My runs** (actions queue offline and sync when back online).
8. Sign in as **viewer** → read-only navigation; the API refuses writes with 403 (verified by the seed).
9. Sign in as **platform** → `#/platform` (platform overview and organizations).
10. Open `.local-run\outbox` → invitation and status-notification emails, marked "development outbox - not delivered".

## 5. Data safety

* Existing data lives in the Docker volume `courier_postgres_data` (Compose name
  `mini-courier-commercial_courier_postgres_data`). No script deletes or recreates it.
* Backups: `local-migrate.ps1` writes one before every migration. To restore into a **separate**
  database, follow `docs/operations/BACKUP_AND_RECOVERY.md` and never overwrite the dev database
  blindly.
* Demo data cannot be removed with a script (by design, nothing here deletes rows). To start a clean
  demo, use a separate disposable database rather than deleting rows from the dev database.
* `.env`, `.env.runtime.local`, `.local-run\` and `backend\.local-object-store\` are git-ignored.
  They contain local secrets, live one-time links (outbox) and data. Do not commit or share them.

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| "Database revision … is not the migration head" | `local-down.ps1`, then `local-migrate.ps1` |
| "Runtime role check failed" | `local-migrate.ps1` (re-creates grants) |
| "Port 8000 is already in use" | stop the other program or `$env:COURIER_LOCAL_PORT = 8010` |
| `local-status` shows worker "refused exit=2/3" | read `.local-run\logs\worker.log` (it names the setting, never a value), fix it, then `local-down` and `local-up` |
| Signed out after restart | expected only if `.env.runtime.local` was deleted (a new auth secret was generated) |
| Demo seed: "already exists with a different password" | set `COURIER_DEMO_PASSWORD` to the password used for the first seed |
