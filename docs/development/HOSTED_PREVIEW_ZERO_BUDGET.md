# Hosted Preview (strictly ₹0)

## Safety boundary

This deployment is a disposable Preview only. It must use a dedicated Neon Free project and
dedicated Preview secrets. Never point it at the local development database, the temporary
FLASHCORE database, any production database, or the existing Vercel project.

The Render Blueprint creates a new service only. It uses `existingResources: create_new`
when planned through Render and must not adopt or update any existing service. The Blueprint
does not create a Render database. The existing workspace already has its single active free
Render Postgres instance, which is unrelated and must remain untouched.

## Free-tier constraints

- Render free web services sleep after 15 minutes without inbound traffic and may take about
  one minute to wake. Their filesystem is ephemeral.
- Render Free Postgres is limited to one active instance per workspace, 1 GB, no backups,
  and expires 30 days after creation. Do not create one in the existing Render workspace.
- Render does not offer free background-worker instances. This Preview container starts the
  worker beside Uvicorn as a compromise; both stop when the free web service sleeps. This is
  not a reliable queue-processing arrangement and is not production architecture.
- Neon Free currently provides an isolated Postgres project with monthly compute and network
  quotas. Compute scales to zero; the database may be suspended when quotas are exhausted.
  Check current limits before use. It is for Preview/testing, not a production guarantee.

## 1. Neon project (manual account step)

Create a new Neon Free project named `mini-courier-commercial-preview` in a suitable region.
Do not import production or local data. Use synthetic demo data only.

Create two separate database roles:
- owner/migration role: used only for explicit schema migration and role provisioning;
- `courier_app`: LOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE,
  owns no tables; used by the app and worker.

Keep the owner and runtime connection strings private. Do not paste them into GitHub or chat.
Use Neon's direct connection string for migrations; use its pooled connection string for the
application only if the provider's pooler supports the application's psycopg connection mode.

## 2. Explicit schema setup (operator-only)

From a trusted local terminal, with the Neon owner connection in a local, untracked environment
file, run the repository's documented migration and role commands. Confirm the current
Alembic head is `20261129_0011`, then create/grant the runtime role and verify
`db_roles.py check` reports RLS enforced. Never run migrations automatically at web startup.

The exact commands depend on the owner URL and the password chosen for `courier_app`; do not
commit either value. Follow `docs/operations/RUNBOOK.md` and `docs/development/LOCAL_DEMONSTRATION_GUIDE.md`.

## 3. Render Preview service

Review the Blueprint plan in the Render Dashboard before approving. It must contain exactly
one new service named `mini-courier-commercial-preview`, plan `free`, branch
`deploy/hosted-preview-zero-budget`, and no database or changes to existing services.
If the plan proposes anything else, do not approve it.

Set these variables in the new service's environment page only:
- `COURIER_DATABASE_URL`: runtime-role URL for the dedicated Neon Preview database;
- `COURIER_AUTH_SECRET`: independently generated random secret, at least 32 characters;
- `COURIER_WEBHOOK_SIGNING_KEY`: independently generated random secret, at least 32 characters;
- `COURIER_PUBLIC_BASE_URL`: exact HTTPS origin assigned to this new Render service.

Do not reuse local, academic, FLASHCORE, or Vercel secrets. Never put secret values in GitHub,
a PR, build arguments, or chat. Do not set production variables on the existing Vercel project.

The app must not start until migrations are current and the runtime role is least-privileged.
The readiness endpoint is `/api/v1/health/ready`.

## 4. Preview limitations

This Preview has no configured live SMTP or S3 object storage. Email delivery and proof-of-delivery
uploads must be treated as unavailable; never tell testers those features work. The worker
shares the web process and sleeps with it, so notifications and webhooks are best-effort only.
No production data, real customer personal information, or real payment credentials are allowed.

## 5. Verification gate

Before sharing the URL with testers, verify:
- deployment branch and commit match the approved Preview branch;
- HTTPS is active and readiness returns 200;
- frontend loads and calls the same-origin API;
- runtime database role is non-superuser, NOBYPASSRLS, and owns no tenant tables;
- migration head is current;
- authentication, organization creation, tenant isolation and shipment CRUD work;
- worker heartbeat is fresh while the service is awake;
- no real customer data or secrets appear in logs or repository;
- the Preview service is isolated from every existing project.

A green CI run is not a hosted verification. Do not call this production-ready.
