"""Worker startup validation (Remediation C).

``scripts/run_worker.py`` calls :func:`preflight` BEFORE it claims any job. Every check is
read-only (no job row is touched), so a failed startup cannot leave jobs half-claimed.
Messages never contain secret values.

Checks
------
1. database connectivity and current schema revision;
2. runtime role safety: in preview/production the role must not be a superuser, must not
   bypass RLS and must not own tenant tables (same rule as the web app);
3. required privileges: EXECUTE on the queue functions, SELECT/UPDATE on background_jobs,
   INSERT on webhook_deliveries and usage_records (PostgreSQL);
4. configuration needed by job handlers: in production a stable webhook signing key and
   SMTP (notifications); in preview these are reported as warnings. Job handlers use no
   object storage today, so storage is not required by the worker;
5. queue availability (``courier_job_health()`` on PostgreSQL, a count on SQLite);
6. heartbeat path writable (supervisors rely on it).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from ..core.settings import AppSettings
from ..db.engine import verify_database
from ..db.tenancy import runtime_role_report

QUEUE_FUNCTIONS = ("courier_claim_jobs(integer, integer)", "courier_job_health()")
TABLE_PRIVILEGES = (("background_jobs", "SELECT"), ("background_jobs", "UPDATE"),
                    ("webhook_deliveries", "INSERT"), ("usage_records", "INSERT"))


@dataclass
class PreflightResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def preflight(settings: AppSettings, engine: Engine, heartbeat: Path) -> PreflightResult:
    result = PreflightResult()
    strict = settings.environment in {"preview", "production"}
    try:
        verify_database(engine)
    except Exception as exc:          # unavailable or wrong schema: stop before anything else
        result.errors.append(f"database not ready ({type(exc).__name__}): check connectivity and run migrations")
        return result
    is_pg = engine.dialect.name == "postgresql"
    result.facts["dialect"] = engine.dialect.name
    if is_pg:
        report = runtime_role_report(engine)
        assert report is not None
        result.facts.update(role=report.role, rls_enforced=report.enforced)
        if not report.enforced:
            msg = "runtime database role bypasses row-level security (superuser, BYPASSRLS or table owner)"
            (result.errors if strict else result.warnings).append(msg)
        try:
            with engine.connect() as conn:
                for fn in QUEUE_FUNCTIONS:
                    if not conn.execute(text("SELECT has_function_privilege(:f, 'EXECUTE')"), {"f": fn}).scalar():
                        result.errors.append(f"missing EXECUTE privilege on {fn}")
                for table, priv in TABLE_PRIVILEGES:
                    if not conn.execute(text("SELECT has_table_privilege(:t, :p)"), {"t": table, "p": priv}).scalar():
                        result.errors.append(f"missing {priv} privilege on {table}")
        except Exception as exc:
            result.errors.append(f"privilege check failed ({type(exc).__name__})")
    if settings.environment == "production" or settings.environment == "preview":
        gaps = []
        if len(os.getenv("COURIER_WEBHOOK_SIGNING_KEY", "")) < 32:
            gaps.append("COURIER_WEBHOOK_SIGNING_KEY (>= 32 chars) is required to sign webhook deliveries")
        if settings.smtp is None:
            gaps.append("COURIER_SMTP_HOST is required to deliver notification jobs")
        (result.errors if settings.environment == "production" else result.warnings).extend(gaps)
    if not result.errors:
        try:
            with engine.connect() as conn:
                if is_pg:
                    health = dict(conn.execute(text("SELECT * FROM courier_job_health()")).mappings().one())
                else:
                    health = {"queued": int(conn.execute(text(
                        "SELECT count(*) FROM background_jobs WHERE status = 'queued'")).scalar() or 0)}
            result.facts["queue"] = {k: int(v) for k, v in health.items()}
        except Exception as exc:
            result.errors.append(f"job queue unavailable ({type(exc).__name__})")
    try:
        heartbeat.parent.mkdir(parents=True, exist_ok=True)
        probe = heartbeat.with_name(heartbeat.name + ".probe")
        probe.write_text("ok")
        probe.unlink()
    except OSError as exc:
        result.errors.append(f"heartbeat path not writable ({type(exc).__name__})")
    return result
