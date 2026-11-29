"""Phase 12: worker reliability - retries, dead letter, stale reclaim, graceful shutdown, tenant scope."""
from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select

from app.api.framework import aware, utcnow
from app.db.customers import BackgroundJob
from app.db.tenancy import tenant_sessionmaker
from app.services.email import CapturingMailer
from app.services.jobs import run_once


def _job(sessions, org_id, **overrides):
    values = dict(organization_id=org_id, job_type="shipment_status_notification", dedupe_key=f"t-{uuid.uuid4()}",
                  payload={"shipment_id": str(uuid.uuid4()), "status": "in_transit"}, status="queued", attempts=0,
                  max_attempts=3, run_after=utcnow() - timedelta(seconds=1), created_at=utcnow())
    values.update(overrides)
    with tenant_sessionmaker(sessions, org_id).begin() as db:
        job = BackgroundJob(**values)
        db.add(job)
        db.flush()
        return job.id


def _get(sessions, org_id, job_id):
    with tenant_sessionmaker(sessions, org_id)() as db:
        return db.scalar(select(BackgroundJob).where(BackgroundJob.id == job_id))


def test_failures_retry_with_backoff_then_dead_letter(make_user, app):
    org = uuid.UUID(make_user("Worker Retry Org").org_id)
    sessions = app.state.services.sessions
    job_id = _job(sessions, org)                          # points at a shipment that does not exist
    counts = run_once(sessions, CapturingMailer())
    job = _get(sessions, org, job_id)
    assert counts["retried"] >= 1 and job.status == "queued" and job.attempts == 1
    assert aware(job.run_after) > utcnow() and "shipment_not_found" in job.last_error
    with tenant_sessionmaker(sessions, org).begin() as db:   # fast-forward the backoff
        db.get(BackgroundJob, job_id).run_after = utcnow() - timedelta(seconds=1)
        db.get(BackgroundJob, job_id).attempts = 2
    run_once(sessions, CapturingMailer())
    job = _get(sessions, org, job_id)
    assert job.status == "failed" and job.attempts == 3 and job.finished_at is not None   # dead letter: kept


def test_stale_running_jobs_are_reclaimed(make_user, app):
    org = uuid.UUID(make_user("Worker Stale Org").org_id)
    sessions = app.state.services.sessions
    stale = _job(sessions, org, status="running", locked_at=utcnow() - timedelta(hours=1))
    fresh = _job(sessions, org, status="running", locked_at=utcnow())
    run_once(sessions, CapturingMailer(), stale_seconds=900)
    assert _get(sessions, org, stale).attempts == 1          # crashed worker's job processed again
    assert _get(sessions, org, fresh).attempts == 0          # another worker's live job untouched


def test_graceful_shutdown_releases_claimed_jobs(make_user, app):
    org = uuid.UUID(make_user("Worker Stop Org").org_id)
    sessions = app.state.services.sessions
    ids = [_job(sessions, org) for _ in range(3)]
    counts = run_once(sessions, CapturingMailer(), should_stop=lambda: True)
    assert counts["released"] >= 3
    for job_id in ids:
        job = _get(sessions, org, job_id)
        assert job.status == "queued" and job.attempts == 0 and job.locked_at is None
