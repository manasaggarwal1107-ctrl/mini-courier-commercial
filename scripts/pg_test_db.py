"""Create or drop a disposable PostgreSQL test database on the local Compose server.

Usage (environment must already contain COURIER_DATABASE_URL from the local .env):
    python scripts/pg_test_db.py create      -> prints the generated test database URL
    python scripts/pg_test_db.py drop <url>  -> drops that generated database only

Safety rules: the admin URL must be loopback on the configured Compose port, the
generated name always starts with ``mini_courier_test_`` and ``drop`` refuses any
database without that prefix. Credentials are never printed except inside the
returned URL, which callers keep in-process (the PowerShell runner never echoes it).
"""
from __future__ import annotations

import os
import sys
import uuid

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

PREFIX = "mini_courier_test_"


def _admin_url():
    raw = os.environ.get("COURIER_DATABASE_URL")
    if not raw:
        sys.exit("COURIER_DATABASE_URL is not set; load the local .env first")
    url = make_url(raw)
    if url.drivername != "postgresql+psycopg" or url.host not in {"127.0.0.1", "localhost"}:
        sys.exit("Refusing: the configured database is not a local loopback PostgreSQL server")
    if url.port != int(os.environ.get("POSTGRES_PORT", "55433")):
        sys.exit("Refusing: the configured port is not the local Compose PostgreSQL port")
    return url


def _connect(url):
    return psycopg.connect(host=url.host, port=url.port, user=url.username, password=url.password,
                           dbname=url.database, autocommit=True)


def create() -> None:
    url = _admin_url()
    name = f"{PREFIX}{uuid.uuid4().hex[:12]}"
    with _connect(url) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    print(url.set(database=name).render_as_string(hide_password=False))


def drop(target: str) -> None:
    admin = _admin_url()
    url = make_url(target)
    if not (url.database or "").startswith(PREFIX) or url.host != admin.host or url.port != admin.port:
        sys.exit("Refusing to drop a database that is not a generated local test database")
    with _connect(admin) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(url.database)))
    print(f"dropped {url.database}")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "create":
        create()
    elif len(sys.argv) == 3 and sys.argv[1] == "drop":
        drop(sys.argv[2])
    else:
        sys.exit(__doc__)
