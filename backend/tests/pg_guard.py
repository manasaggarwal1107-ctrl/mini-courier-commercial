"""Safety guard for PostgreSQL integration tests (Remediation B).

Tests that talk to PostgreSQL must only ever touch a generated, disposable test database
on a loopback server. The expected port comes from ``POSTGRES_PORT`` - the same variable the
local Compose file and ``scripts/pg_test_db.py`` use - defaulting to the local Compose port
55433. GitHub Actions publishes its service on 5432 and sets ``POSTGRES_PORT=5432``.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

from sqlalchemy.engine import make_url

LOCAL_DEFAULT_PORT = 55433
TEST_DB_PREFIXES = ("mini_courier_test_", "mini_courier_phase02_test_")


def expected_port(env: Optional[Mapping[str, str]] = None) -> int:
    env = os.environ if env is None else env
    raw = (env.get("POSTGRES_PORT") or "").strip()
    return int(raw) if raw else LOCAL_DEFAULT_PORT


def disposable_pg_url(raw: str, env: Optional[Mapping[str, str]] = None) -> str:
    """Return ``raw`` if it is a disposable loopback test database on the configured port, else raise."""
    url = make_url(raw)
    problems = []
    if url.drivername != "postgresql+psycopg":
        problems.append("driver must be postgresql+psycopg")
    if url.host not in {"127.0.0.1", "localhost"}:
        problems.append("host must be loopback")
    if url.port != expected_port(env):
        problems.append(f"port {url.port} does not match POSTGRES_PORT ({expected_port(env)})")
    if not (url.database or "").startswith(TEST_DB_PREFIXES):
        problems.append("database name is not a generated test database")
    if problems:
        raise AssertionError("Refusing to use this database for tests: " + "; ".join(problems))
    return raw
