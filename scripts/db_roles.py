"""Least-privilege PostgreSQL roles for Mini Courier Commercial (Phase 12).

Two roles are required wherever RLS must hold:

* the **owner / migration role** (owns every table, runs Alembic; bypasses RLS
  because it owns the tables) - in local development this is the Compose
  ``POSTGRES_USER``;
* the **runtime role** used by the web app and the worker: LOGIN, NOSUPERUSER,
  NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, owns nothing, DML only.

Commands (the owner URL is read from ``--owner-url-env``, default
COURIER_MIGRATION_DATABASE_URL, falling back to COURIER_DATABASE_URL; nothing
secret is printed unless a command's documented output is a URL for in-process use):

    python scripts/db_roles.py grant --role courier_app
        Idempotently (re)apply runtime grants and default privileges. Run after
        every migration in every environment. The role must already exist.
    python scripts/db_roles.py create --role courier_app --password-env COURIER_APP_DB_PASSWORD
        Create the runtime role (password taken from the named environment variable).
    python scripts/db_roles.py check [--url-env COURIER_DATABASE_URL]
        Report whether RLS is enforced for the role in that URL (no secrets printed).
    python scripts/db_roles.py provision-test <owner_url>
        Disposable test databases only: create ``<db>_app`` with a random password,
        grant, and print the runtime URL on stdout for the calling test runner.
    python scripts/db_roles.py drop-test-role <owner_url>
        Drop the ``<db>_app`` role of a disposable test database.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

TEST_PREFIX = "mini_courier_test_"
_ROLE = re.compile(r"^[a-z_][a-z0-9_]{2,62}$")


def _connect(url):
    return psycopg.connect(host=url.host, port=url.port, user=url.username, password=url.password,
                           dbname=url.database, autocommit=True)


def _owner_url(env_name: str):
    raw = os.environ.get(env_name) or os.environ.get("COURIER_DATABASE_URL")
    if not raw:
        sys.exit(f"{env_name} / COURIER_DATABASE_URL is not set")
    return make_url(raw)


def _check_role(role: str) -> str:
    if not _ROLE.match(role):
        sys.exit("Role names must be lower-case identifiers (3-63 characters)")
    return role


def create_role(conn, role: str, password: str) -> None:
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
    stmt = "ALTER ROLE {} " if exists else "CREATE ROLE {} "
    conn.execute(sql.SQL(stmt + "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION "
                         "INHERIT PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))


def grant(conn, role: str, database: str) -> None:
    ident = sql.Identifier(role)
    owner = conn.execute("SELECT current_user").fetchone()[0]
    statements = [
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), ident),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident),
        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(ident),
        sql.SQL("REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM {}").format(ident),
        sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(ident),
        sql.SQL("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO {}").format(ident),
        sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}").format(sql.Identifier(owner), ident),
        sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT USAGE, SELECT ON SEQUENCES TO {}").format(sql.Identifier(owner), ident),
        sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT EXECUTE ON FUNCTIONS TO {}").format(sql.Identifier(owner), ident),
    ]
    for stmt in statements:
        conn.execute(stmt)


def report(url) -> int:
    from sqlalchemy import create_engine
    from app.db.tenancy import runtime_role_report
    engine = create_engine(url)
    try:
        r = runtime_role_report(engine)
    finally:
        engine.dispose()
    if r is None:
        print("not PostgreSQL: RLS does not apply")
        return 1
    print(f"role={r.role} superuser={r.superuser} bypassrls={r.bypass_rls} owns_tenant_tables={r.owns_tenant_tables} "
          f"rls_tables={r.rls_tables}/{r.rls_tables_expected} enforced={r.enforced}")
    return 0 if r.enforced else 1


def _test_url(raw: str):
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost"} or not (url.database or "").startswith(TEST_PREFIX):
        sys.exit("Refusing: not a generated local disposable test database")
    return url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("grant", "create"):
        p = sub.add_parser(name)
        p.add_argument("--role", required=True)
        p.add_argument("--owner-url-env", default="COURIER_MIGRATION_DATABASE_URL")
        if name == "create":
            p.add_argument("--password-env", required=True)
    p = sub.add_parser("check")
    p.add_argument("--url-env", default="COURIER_DATABASE_URL")
    for name in ("provision-test", "drop-test-role"):
        sub.add_parser(name).add_argument("owner_url")
    args = parser.parse_args()

    if args.cmd == "check":
        raw = os.environ.get(args.url_env)
        if not raw:
            sys.exit(f"{args.url_env} is not set")
        return report(make_url(raw))
    if args.cmd in {"grant", "create"}:
        role = _check_role(args.role)
        url = _owner_url(args.owner_url_env)
        with _connect(url) as conn:
            if args.cmd == "create":
                password = os.environ.get(args.password_env) or ""
                if len(password) < 16:
                    sys.exit(f"{args.password_env} must hold a password of at least 16 characters")
                create_role(conn, role, password)
            grant(conn, role, url.database)
        print(f"{args.cmd}: role {role} configured")
        return 0
    url = _test_url(args.owner_url)
    role = f"{url.database}_app"
    with _connect(url) as conn:
        if args.cmd == "drop-test-role":
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(sql.SQL("REASSIGN OWNED BY {} TO CURRENT_USER").format(sql.Identifier(role)))
                conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
            print(f"dropped role {role}")
            return 0
        password = secrets.token_urlsafe(24)
        create_role(conn, role, password)
        grant(conn, role, url.database)
    print(url.set(username=role, password=password).render_as_string(hide_password=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
