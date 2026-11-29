# Operations Runbook

## Health and monitoring

| Signal | Source | Alert when |
|---|---|---|
| Liveness | `GET /api/v1/health/live` | non-200 for 2 min |
| Readiness | `GET /api/v1/health/ready` (DB reachable + schema current) | non-200 for 2 min |
| 5xx rate | structured access log (`logger=courier.access`, `status>=500`) or `/api/v1/platform/metrics` | > 1 % of requests over 5 min |
| Latency | access log `duration_ms` | p95 > 1 s over 10 min |
| Worker | `python scripts/run_worker.py --health` (heartbeat age, stale jobs) | heartbeat older than 2 min or `stale_running > 0` |
| Dead letters | `courier_job_health().dead_letter` (via metrics endpoint) | any increase |
| Database | provider metrics: connections, replication/PITR lag, storage | connections > 80 % of limit; backups failing |
| Security | `audit_events` actions `auth.refresh_reuse_detected`, spikes of `rate_limited` responses | any reuse detection; sustained 429 spikes |

Logs are JSON lines on stdout with `request_id` (also returned to clients in `X-Request-ID`), `correlation_id` (an inbound `X-Request-ID` if valid), `organization_id`, `actor_user_id`, `operation`, `duration_ms`, `result`, `error_class`. Secrets are redacted by the formatter. Error monitoring integration point: forward `level=ERROR` lines to the chosen provider (none configured; needs owner approval).

## Worker supervision

Before claiming any job the worker runs a read-only **preflight** (`app/services/worker_preflight.py`): database reachable and schema current; runtime role not superuser/BYPASSRLS/owner (error in preview/production, warning in development); EXECUTE on the queue functions and the table privileges it needs; in production a stable `COURIER_WEBHOOK_SIGNING_KEY` and SMTP; queue readable; heartbeat path writable. On failure it logs `worker preflight failed` with the reason (never a secret value) and exits with **code 3** having claimed nothing (configuration errors exit 2). Alert on repeated exit 3 instead of hot-restarting. Execution is bounded by 10 s SMTP/HTTP socket timeouts and per-job PostgreSQL `statement_timeout`/`lock_timeout`; pure-Python work cannot be interrupted safely, so a job that still overruns is logged as `job exceeded its time budget` and kept as succeeded (it is never failed after its side effects, which would duplicate e-mails or webhooks on retry).

Run as its own service with restart-on-failure (systemd `Restart=always`, container restart policy, or a platform daemon). Stop with SIGTERM: the current job finishes and claimed-but-unstarted jobs return to `queued`. Crashed workers' jobs are reclaimed after 15 minutes (`courier_claim_jobs` stale rule) — handlers are idempotent (notifications deduplicated at enqueue; webhooks carry a stable event id for receivers to dedupe). Jobs failing `max_attempts` times stay as `failed` (dead letter) with `last_error`; requeue manually after fixing the cause:
```sql
-- as an operator, inside the organization's scope
SELECT set_config('app.organization_id', '<org-uuid>', true);
UPDATE background_jobs SET status='queued', attempts=0, run_after=now() WHERE id='<job-uuid>';
```

## Rotate the signing key (`COURIER_AUTH_SECRET`)

1. Generate a new key (≥32 chars). 2. Set `COURIER_AUTH_SECRET=<new>` and `COURIER_AUTH_SECRET_PREVIOUS=<old>`; deploy all instances. New tokens are signed with the new `kid`; existing access/CSRF tokens still verify. 3. After at least one session lifetime (14 days — CSRF tokens are re-derived from the session) remove `COURIER_AUTH_SECRET_PREVIOUS` and redeploy. In a compromise, skip step 3's wait and also run "revoke all sessions" (below).

## Rotate the webhook master key

Changing `COURIER_WEBHOOK_SIGNING_KEY` changes every endpoint's secret at once. Prefer per-endpoint rotation (`POST /webhooks/{id}/rotate-secret`). For a master-key change, notify integrators first and rotate during a maintenance window.

## Incident response (outline — requires owner/legal completion)

1. **Detect & triage**: identify scope from logs (request ids, organization ids). Severity: S1 data exposure / outage, S2 degraded, S3 minor.
2. **Contain**: suspend an organization (`PATCH /api/v1/platform/organizations/{id}/status`) or subscription; revoke sessions (`UPDATE auth_sessions SET revoked_at=now(), revoke_reason='incident' WHERE revoked_at IS NULL;`); revoke API keys; rotate secrets as above; disable webhooks.
3. **Eradicate & recover**: fix, redeploy, restore from backup if data was corrupted (BACKUP_AND_RECOVERY.md).
4. **Notify**: personal-data breach notification duties and timelines depend on jurisdiction (e.g. GDPR 72 h, India DPDP rules) — **legal review required**; templates not yet approved.
5. **Review**: post-incident report within 5 working days; add tests for the root cause.

## Routine

- After each migration: `python scripts/db_roles.py grant --role <runtime>` and `python scripts/db_roles.py check`.
- Weekly: dependency audit (`pip-audit -r backend/requirements.lock`, `npm audit`), dead-letter review.
- Quarterly: backup restore drill on the production platform; access review of platform admins and owners.
