# Deployment Architecture (prepared, NOT deployed)

Status: **design prepared; nothing has been deployed, no cloud resource was created, and no existing project or deployment setting was read or changed.** Every provider choice below is a recommendation awaiting owner approval.

## Target topology

```mermaid
flowchart LR
  U[Users / couriers / customers] --> E[CDN + TLS edge]
  E -->|static assets, index.html, sw.js| F[Frontend hosting]
  E -->|/api/*| A[Python app service x2+]
  A --> P[(Managed PostgreSQL 17<br/>PITR, encrypted)]
  W[Worker service x1+] --> P
  W -->|signed webhooks| X[Customer endpoints]
  A --> S[(Private object storage<br/>S3-compatible)]
  A --> M[SMTP relay]
  A --> L[Log/metrics sink]
  W --> L
```

| Component | Requirement | Notes |
|---|---|---|
| Frontend | Static hosting + CDN for `frontend/dist` (same origin as the API, or a reverse-proxy rule `/api/* → app`) | The SPA is same-origin by design (no CORS). Hashed chunks cacheable for a year; `index.html` and `sw.js` `no-cache` (the app already sets these headers). |
| App service | Long-running Python 3.13 process (`uvicorn app.main:app`, ≥2 instances, health checks `/api/v1/health/live` and `/ready`) | Stateless; any instance can serve any request. Rate limits and idempotency live in PostgreSQL. |
| Worker | Separate always-on process `python scripts/run_worker.py --interval 10`, supervised (restart on exit), health `run_worker.py --health` | Required for notifications and webhook delivery. SIGTERM-safe. |
| Database | Managed PostgreSQL 17 with point-in-time recovery, encryption at rest, private networking | Two roles: owner (migrations, CI/CD only) and runtime (`scripts/db_roles.py`). |
| Shared limiter | PostgreSQL (current implementation) | Redis is **not** required today; revisit only if limiter write volume becomes a measured bottleneck. |
| Object storage | Private S3-compatible bucket (`COURIER_OBJECT_STORAGE=s3`), versioning + lifecycle rules | Adapter implemented, not yet verified against a live bucket. |
| Email | Transactional SMTP relay | Required in production (startup check). |
| Observability | JSON logs to stdout → platform log sink; alerts on 5xx rate, readiness failures, worker heartbeat age, dead-letter count | No telemetry is sent anywhere by the app itself. |

## Platform evaluation

- **Vercel** (frontend): a good fit for the static SPA and CDN. Vercel also runs Python functions, Services and long-running Daemons; if the owner prefers one vendor, the API could run as a Vercel Service and the worker as a Daemon. This needs a proof of concept (connection pooling to PostgreSQL from short-lived instances, request body limits of 4.5 MB vs. our 1 MB cap, graceful shutdown) before commitment. The repository does not currently contain a `vercel.json`; nothing about any existing Vercel project was inspected or changed.
- **Dedicated container platform** (e.g. Render, Fly.io, Railway, AWS ECS/App Runner, Google Cloud Run with min instances): the most direct fit for a long-running ASGI app plus a worker, with managed PostgreSQL in the same region.
- **The old `/tmp` arrangement is not acceptable**: no business data may live on an instance filesystem. The app enforces this (local-dev storage is refused outside development/test; SQLite is refused outside tests).

## Release procedure (when authorised)

1. Provision managed PostgreSQL; create the owner role (platform default) and the runtime role (`db_roles.py create`).
2. Run migrations **as the owner role from CI/CD or an operator shell** — never on app start: `alembic upgrade head`, then `python scripts/db_roles.py grant --role <runtime>`.
3. Set all production variables (`ENVIRONMENT_CONFIGURATION.md`) in the host secret store. The app refuses to start if any required item is missing, if RLS is not enforced for its role, or if the schema revision is not current.
4. Deploy app instances (connected as the runtime role) and the worker; verify `/health/ready`, a sign-in, and `scripts/db_roles.py check`.
5. Roll back by redeploying the previous build; migrations are additive and reversible (`alembic downgrade <rev>` only after a verified backup).
