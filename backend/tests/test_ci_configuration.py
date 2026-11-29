"""Remediation B: PostgreSQL port handling for local and CI runs, and workflow consistency checks.

The workflow is checked textually (no YAML dependency): each job that starts a PostgreSQL
service must publish a port, declare the same POSTGRES_PORT, and point every database URL at it.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from pg_guard import LOCAL_DEFAULT_PORT, disposable_pg_url, expected_port

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def test_local_default_port_is_preserved():
    assert expected_port({}) == LOCAL_DEFAULT_PORT == 55433
    assert disposable_pg_url("postgresql+psycopg://u:p@127.0.0.1:55433/mini_courier_test_abc", {})


def test_ci_service_port_is_respected():
    env = {"POSTGRES_PORT": "5432"}
    assert disposable_pg_url("postgresql+psycopg://u:p@127.0.0.1:5432/mini_courier_test_ci", env)
    with pytest.raises(AssertionError, match="does not match POSTGRES_PORT"):
        disposable_pg_url("postgresql+psycopg://u:p@127.0.0.1:5432/mini_courier_test_ci", {})


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://u:p@db.example.com:55433/mini_courier_test_x",     # not loopback
    "postgresql+psycopg://u:p@127.0.0.1:55433/mini_courier_dev",             # not a test database
    "postgresql://u:p@127.0.0.1:55433/mini_courier_test_x",                  # wrong driver
])
def test_guard_still_refuses_unsafe_targets(url):
    with pytest.raises(AssertionError):
        disposable_pg_url(url, {})


def _jobs(text: str) -> dict[str, str]:
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"\n  ([a-z][a-z0-9_-]*):\n", "\n" + body)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def test_workflow_postgres_ports_are_consistent():
    jobs = _jobs(WORKFLOW.read_text(encoding="utf-8"))
    pg_jobs = {name: job for name, job in jobs.items() if "image: postgres:17" in job}
    assert set(pg_jobs) == {"backend", "browser"}
    for name, job in pg_jobs.items():
        published = re.search(r'ports: \["(\d+):5432"\]', job)
        declared = re.search(r'POSTGRES_PORT: "(\d+)"', job)
        assert published and declared, name
        assert published.group(1) == declared.group(1) == "5432", name
        for url_port in re.findall(r"postgresql\+psycopg://[^@\s]+@127\.0\.0\.1:(\d+)/", job):
            assert url_port == declared.group(1), (name, url_port)


def test_workflow_runs_every_required_gate():
    text = WORKFLOW.read_text(encoding="utf-8")
    for needle in ("alembic upgrade head", "db_roles.py provision-test", "COURIER_TEST_ADMIN_DATABASE_URL",
                   "pytest backend/tests", 'COURIER_TEST_DATABASE_URL: ""', "pip-audit", "npm audit",
                   "npm run typecheck", "npm run test:unit", "npm run build",
                   "playwright install --with-deps chromium firefox webkit", "npx playwright test"):
        assert needle in text, needle
