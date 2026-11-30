"""Remediation C: worker startup validation and bounded/safe job execution."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text

from app.api.framework import utcnow
from app.core.settings import AppSettings, SmtpSettings
from app.db.customers import BackgroundJob
from app.db.engine import CURRENT_SCHEMA_REVISION
from app.db.tenancy import tenant_sessionmaker
from app.services import jobs
from app.services.email import CapturingMailer
from app.services.worker_preflight import preflight

ROOT = Path(__file__).resolve().parents[2]
ADMIN_URL = os.getenv("COURIER_TEST_ADMIN_DATABASE_URL")


def test_normal_startup_passes_and_reports_queue(app, tmp_path):
    result = preflight(AppSettings(environment="test", database_url="x"), app.state.database_engine, tmp_path / "hb")
    assert result.ok, result.errors
    assert "queue" in result.facts and result.facts["dialect"] in {"sqlite", "postgresql"}


def test_unavailable_database_fails_before_anything_else(tmp_path):
    engine = create_engine("postgresql+psycopg://nobody:nothing@127.0.0.1:1/none", connect_args={"connect_timeout": 2})
    try:
        result = preflight(AppSettings(environment="test", database_url="x"), engine, tmp_path / "hb")
    finally:
        engine.dispose()
    assert not result.ok and result.errors[0].startswith("database not ready")
    assert "nothing" not in " ".join(result.errors)                       # no credential echoed


def test_missing_queue_is_detected(tmp_path):
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'noqueue.sqlite3'}")
    with engine.begin() as c:   # schema revision present, queue table missing
        c.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
        c.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": CURRENT_SCHEMA_REVISION})
    result = preflight(AppSettings(environment="test", database_url="x"), engine, tmp_path / "hb")
    engine.dispose()
    assert any("job queue unavailable" in e for e in result.errors)


def test_production_requires_signing_key_and_smtp(app, tmp_path, monkeypatch):
    monkeypatch.delenv("COURIER_WEBHOOK_SIGNING_KEY", raising=False)
    prod = AppSettings(environment="production", database_url="x", auth_secret="s" * 40, auth_secret_ephemeral=False)
    errors = " ".join(preflight(prod, app.state.database_engine, tmp_path / "hb").errors)
    assert "COURIER_WEBHOOK_SIGNING_KEY" in errors and "COURIER_SMTP_HOST" in errors
    monkeypatch.setenv("COURIER_WEBHOOK_SIGNING_KEY", "k" * 40)
    ok = AppSettings(environment="production", database_url="x", auth_secret="s" * 40, auth_secret_ephemeral=False,
                     smtp=SmtpSettings(host="smtp.example.com", port=587))
    remaining = preflight(ok, app.state.database_engine, tmp_path / "hb").errors
    assert not any("SIGNING_KEY" in e or "SMTP" in e for e in remaining)


def test_unwritable_heartbeat_path_fails(app, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    result = preflight(AppSettings(environment="test", database_url="x"), app.state.database_engine, blocker / "hb")
    assert any("heartbeat" in e for e in result.errors)


def test_insufficient_privileges_and_unsafe_role_are_refused(is_postgres, database_url, tmp_path):
    if not is_postgres or not ADMIN_URL:
        pytest.skip("requires the disposable PostgreSQL server")
    import psycopg
    from psycopg import sql
    from sqlalchemy.engine import make_url
    admin = make_url(ADMIN_URL)
    role, password = f"{admin.database}_bare", uuid.uuid4().hex
    with psycopg.connect(host=admin.host, port=admin.port, user=admin.username, password=admin.password,
                         dbname=admin.database, autocommit=True) as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(admin.database), sql.Identifier(role)))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
        c.execute(sql.SQL("GRANT SELECT ON alembic_version TO {}").format(sql.Identifier(role)))
    bare = create_engine(admin.set(username=role, password=password))
    owner = create_engine(ADMIN_URL)
    try:
        errors = " ".join(preflight(AppSettings(environment="test", database_url="x"), bare, tmp_path / "hb").errors)
        assert "missing EXECUTE privilege on courier_claim_jobs" in errors and "missing UPDATE privilege on background_jobs" in errors
        prod = AppSettings(environment="production", database_url="x", auth_secret="s" * 40, auth_secret_ephemeral=False)
        owner_errors = " ".join(preflight(prod, owner, tmp_path / "hb").errors)
        assert "bypasses row-level security" in owner_errors
        dev_warn = preflight(AppSettings(environment="development", database_url="x"), owner, tmp_path / "hb")
        assert any("bypasses" in w for w in dev_warn.warnings) and not any("bypasses" in e for e in dev_warn.errors)
    finally:
        bare.dispose()
        owner.dispose()
        with psycopg.connect(host=admin.host, port=admin.port, user=admin.username, password=admin.password,
                             dbname=admin.database, autocommit=True) as c:
            c.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            c.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_worker_process_exits_without_claiming_when_preflight_fails(make_user, app, is_postgres, database_url, tmp_path):
    if not is_postgres:
        pytest.skip("the worker process only runs against PostgreSQL")
    org = uuid.UUID(make_user("Preflight Org").org_id)
    with tenant_sessionmaker(app.state.services.sessions, org).begin() as db:
        job = BackgroundJob(organization_id=org, job_type="shipment_status_notification", dedupe_key=f"pf-{uuid.uuid4()}",
                            payload={"shipment_id": str(uuid.uuid4())}, status="queued", attempts=0, max_attempts=3,
                            run_after=utcnow() - timedelta(seconds=1), created_at=utcnow())
        db.add(job)
        db.flush()
        job_id = job.id
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COURIER_SMTP", "COURIER_WEBHOOK"))}
    env.update(APP_ENV="production", COURIER_DATABASE_URL=database_url, COURIER_AUTH_SECRET="s" * 40,
               COURIER_WORKER_HEARTBEAT=str(tmp_path / "hb"))
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_worker.py"), "--once"], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 3, done.stderr[-1500:]
    assert "worker preflight failed" in done.stderr and "s" * 40 not in done.stderr
    with tenant_sessionmaker(app.state.services.sessions, org)() as db:
        untouched = db.get(BackgroundJob, job_id)
        assert untouched.status == "queued" and untouched.attempts == 0 and untouched.locked_at is None


def test_over_budget_job_is_not_failed_after_its_side_effects(make_user, app, monkeypatch):
    """Regression: the old post-hoc timeout marked a SUCCESSFUL job failed, so it was retried (duplicate e-mail)."""
    org = uuid.UUID(make_user("Budget Org").org_id)
    calls = []

    def slow_handler(db, job, mailer, base_url):
        calls.append(job.id)
        time.sleep(0.3)
        return {"status": "succeeded", "sent": 1}
    monkeypatch.setitem(jobs.HANDLERS, "shipment_status_notification", slow_handler)
    with tenant_sessionmaker(app.state.services.sessions, org).begin() as db:
        job = BackgroundJob(organization_id=org, job_type="shipment_status_notification", dedupe_key=f"b-{uuid.uuid4()}",
                            payload={}, status="queued", attempts=0, max_attempts=3,
                            run_after=utcnow() - timedelta(seconds=1), created_at=utcnow())
        db.add(job)
        db.flush()
        job_id = job.id
    jobs.run_once(app.state.services.sessions, CapturingMailer(), job_timeout_s=0.1)
    jobs.run_once(app.state.services.sessions, CapturingMailer(), job_timeout_s=0.1)
    with tenant_sessionmaker(app.state.services.sessions, org)() as db:
        done = db.scalar(select(BackgroundJob).where(BackgroundJob.id == job_id))
        assert done.status == "succeeded" and done.attempts == 1 and done.result["over_budget_s"] >= 0.1
    assert calls.count(job_id) == 1                                           # side effect ran exactly once


def test_worker_stops_gracefully_when_the_stop_file_appears(is_postgres, database_url, tmp_path):
    """Windows supervisors cannot send SIGTERM: the stop file ends the loop cleanly (exit 0)."""
    if not is_postgres:
        pytest.skip("the worker process only runs against PostgreSQL")
    stop_file, heartbeat = tmp_path / "worker.stop", tmp_path / "hb"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COURIER_SMTP", "COURIER_DEV_OUTBOX"))}
    env.update(APP_ENV="development", COURIER_DATABASE_URL=database_url, COURIER_WORKER_HEARTBEAT=str(heartbeat))
    proc = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "run_worker.py"), "--interval", "30",
                             "--stop-file", str(stop_file)], env=env, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 90
        while not heartbeat.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
        assert heartbeat.exists(), "worker never completed a pass"
        stop_file.write_text("stop")
        assert proc.wait(timeout=30) == 0           # well inside the 30 s poll interval
        assert "worker stopped gracefully" in proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
