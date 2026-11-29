"""Background job worker (Phase 08/09 notifications).

Only one job type is needed today: ``shipment_status_notification``. Jobs are:
* durable rows in ``background_jobs`` (enqueued in the same transaction as the
  status change, deduplicated by ``(organization_id, job_type, dedupe_key)``);
* claimed with ``FOR UPDATE SKIP LOCKED`` so several workers can run safely;
* processed inside the job's own organization scope - a payload referencing a
  record of another organization is simply "not found" and the job fails;
* retried with exponential backoff, keeping ``attempts`` and ``last_error``.

Without SMTP the job finishes as ``skipped`` with reason ``email_not_configured``;
nothing is reported as sent.

Run: ``python scripts/run_worker.py --once`` (or without ``--once`` to poll).
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta
from typing import Any, Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from ..api.framework import utcnow
from ..db.customers import BackgroundJob, CustomerAccount
from ..db.identity import Organization, User
from ..db.operations import Shipment
from ..db.tenancy import bind_tenant
from ..repositories.tenant import TenantRepository
from .email import OutboundEmail
from .public_tracking import PUBLIC_LABELS

log = logging.getLogger("courier.jobs")


class JobFailed(Exception):
    pass


def _notify(db: Session, job: BackgroundJob, mailer: Any, base_url: str) -> dict[str, Any]:
    repo = TenantRepository(db, job.organization_id)
    try:
        shipment_id = uuid.UUID(str(job.payload.get("shipment_id")))
    except ValueError:
        raise JobFailed("invalid payload") from None
    shipment = repo.get(Shipment, shipment_id)
    if shipment is None:
        raise JobFailed("shipment_not_found")
    org = db.get(Organization, job.organization_id)
    rows = db.execute(select(CustomerAccount, User.email).join(User, User.id == CustomerAccount.user_id).where(
        CustomerAccount.organization_id == job.organization_id, CustomerAccount.customer_id == shipment.customer_id,
        CustomerAccount.status == "active", User.status == "active")).all()
    opted = [email for account, email in rows if (account.notification_prefs or {}).get("status_updates")]
    if not opted:
        return {"status": "skipped", "reason": "no_opted_in_recipients"}
    if not getattr(mailer, "configured", False):
        return {"status": "skipped", "reason": "email_not_configured", "recipients": len(opted)}
    label = PUBLIC_LABELS.get(str(job.payload.get("status")), str(job.payload.get("status")))
    sent = 0
    for email in opted:
        if mailer.deliver(OutboundEmail(
                to=email, subject=f"{shipment.tracking_number}: {label}",
                body=f"Your shipment {shipment.tracking_number} with {org.name if org else 'your courier'} is now: "
                     f"{label}.\n\nTrack it: {base_url}/#/track/{shipment.tracking_number}")):
            sent += 1
    if sent == 0:
        raise JobFailed("mail delivery failed")
    return {"status": "succeeded", "sent": sent, "recipients": len(opted)}


def _deliver_webhook(db: Session, job: BackgroundJob, mailer: Any, base_url: str) -> dict[str, Any]:
    from .integrations import deliver
    return deliver(db, job, mailer, base_url)


HANDLERS = {"shipment_status_notification": _notify, "webhook_delivery": _deliver_webhook}


def _claim(sessions: sessionmaker[Session], limit: int, stale_seconds: int) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Claim queued (or stale ``running``) jobs.

    PostgreSQL: through ``courier_claim_jobs`` (SECURITY DEFINER, ``SKIP LOCKED``),
    which returns only ids - the worker's runtime role cannot read job payloads
    of any organization until it binds that job's tenant (RLS).
    SQLite (tests only): the equivalent query.
    """
    with sessions.begin() as db:
        if db.get_bind().dialect.name == "postgresql":
            rows = db.execute(text("SELECT job_id, organization_id FROM courier_claim_jobs(:n, :s)"),
                              {"n": limit, "s": stale_seconds}).all()
            return [(r[0], r[1]) for r in rows]
        stale_before = utcnow() - timedelta(seconds=max(60, stale_seconds))
        claimed = list(db.scalars(select(BackgroundJob).where(
            ((BackgroundJob.status == "queued") & (BackgroundJob.run_after <= utcnow()))
            | ((BackgroundJob.status == "running") & (BackgroundJob.locked_at < stale_before)))
            .order_by(BackgroundJob.created_at).limit(limit).with_for_update(skip_locked=True)))
        for job in claimed:
            job.status, job.locked_at = "running", utcnow()
        return [(j.id, j.organization_id) for j in claimed]


def run_once(sessions: sessionmaker[Session], mailer: Any, *, base_url: str = "", limit: int = 20,
             stale_seconds: int = 900, job_timeout_s: float = 60.0,
             should_stop: Callable[[], bool] = lambda: False) -> dict[str, int]:
    """Process one batch. Each job runs in its own transaction bound to its own tenant.

    * failures are recorded (``last_error``) and retried with exponential backoff;
      after ``max_attempts`` the job is ``failed`` (the dead-letter state: kept,
      visible, never retried automatically);
    * execution is BOUNDED where that is safe: outbound SMTP and webhook calls have
      10 s socket timeouts, and on PostgreSQL every job transaction runs with
      ``statement_timeout`` / ``lock_timeout``. Pure-Python work cannot be interrupted
      safely (a killed thread could leave the session mid-transaction), so a job that
      still exceeds ``job_timeout_s`` is only LOGGED as over budget - it is never
      marked failed after its side effects ran (that would cause duplicate e-mails or
      webhook deliveries on retry). A worker that hangs or dies is recovered by the
      stale-claim rule below;
    * a worker that dies mid-job leaves it ``running``; it is reclaimed after
      ``stale_seconds``. Handlers must therefore be idempotent (notification jobs
      are deduplicated at enqueue time and only send after the claim).
    * ``should_stop`` is checked between jobs for graceful shutdown; unprocessed
      claimed jobs are released back to ``queued``.
    """
    counts = {"succeeded": 0, "skipped": 0, "failed": 0, "retried": 0, "released": 0}
    claimed = _claim(sessions, limit, stale_seconds)
    for index, (job_id, org_id) in enumerate(claimed):
        if should_stop():
            _release(sessions, claimed[index:])
            counts["released"] += len(claimed) - index
            break
        with sessions.begin() as db:
            bind_tenant(db, org_id)
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT set_config('statement_timeout', :t, true), set_config('lock_timeout', :l, true)"),
                           {"t": f"{int(job_timeout_s * 1000)}ms", "l": "5000ms"})
            job = db.scalar(select(BackgroundJob).where(BackgroundJob.organization_id == org_id,
                                                        BackgroundJob.id == job_id))
            if job is None:          # cannot happen under a correct claim; never process blind
                log.warning("claimed job not visible in its tenant scope", extra={"job_id": str(job_id)})
                continue
            job.attempts += 1
            started = time.monotonic()
            try:
                handler = HANDLERS.get(job.job_type)
                if handler is None:
                    raise JobFailed(f"unknown job type {job.job_type}")
                outcome = handler(db, job, mailer, base_url.rstrip("/"))
                elapsed = time.monotonic() - started
                if elapsed > job_timeout_s:   # side effects already happened: record, never fail/retry
                    log.warning("job exceeded its time budget", extra={"job_id": str(job.id), "elapsed_s": round(elapsed, 1),
                                                                      "organization_id": str(org_id)})
                    outcome = {**outcome, "over_budget_s": round(elapsed, 1)}
                job.status, job.result, job.finished_at, job.last_error = outcome["status"], outcome, utcnow(), None
                counts[outcome["status"]] += 1
            except Exception as exc:  # recorded on the job; never re-raised into the worker loop
                job.last_error = f"{type(exc).__name__}: {exc}"[:500]
                if job.attempts >= job.max_attempts:
                    job.status, job.finished_at = "failed", utcnow()
                    counts["failed"] += 1
                else:
                    job.status, job.run_after = "queued", utcnow() + timedelta(minutes=2 ** job.attempts)
                    counts["retried"] += 1
                log.info("job attempt failed", extra={"job_id": str(job.id), "attempt": job.attempts,
                                                      "error_class": type(exc).__name__,
                                                      "organization_id": str(org_id)})
    return counts


def _release(sessions: sessionmaker[Session], jobs: list[tuple[uuid.UUID, uuid.UUID]]) -> None:
    for job_id, org_id in jobs:
        with sessions.begin() as db:
            bind_tenant(db, org_id)
            job = db.scalar(select(BackgroundJob).where(BackgroundJob.organization_id == org_id,
                                                        BackgroundJob.id == job_id))
            if job is not None and job.status == "running":
                job.status, job.locked_at = "queued", None


def queue_health(sessions: sessionmaker[Session]) -> dict[str, Any]:
    """Aggregate queue counters for the worker health check (no payloads, no tenant data)."""
    with sessions.begin() as db:
        if db.get_bind().dialect.name == "postgresql":
            row = db.execute(text("SELECT * FROM courier_job_health()")).mappings().one()
            return dict(row)
    return {}
