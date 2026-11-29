"""Backup / restore drill against DISPOSABLE local databases (Phase 12).

    . .\\scripts\\load-dev-env.ps1
    .venv\\Scripts\\python.exe scripts\\backup_restore_drill.py --workdir <scratch dir> [--report docs/operations/BACKUP_DRILL_RESULTS.md]

Steps (each timed):
 1. create a generated ``mini_courier_test_drill_*`` database, migrate it to head,
    provision the restricted runtime role;
 2. seed it through the real application API (two organizations with shipments,
    couriers, vehicles and tracking events) as the restricted role;
 3. ``pg_dump -Fc`` (custom format, compressed) and SHA-256 of the dump file;
 4. restore into a second generated database with ``pg_restore``;
 5. verify: alembic revision, per-table row counts, content checksums of every
    table, RLS enabled + policies present, SECURITY DEFINER functions present,
    and that the restored database serves the application (readiness + a login);
 6. drop both disposable databases and the generated role.

The development database is never read, dumped or modified. Nothing secret is
printed. The dump stays in ``--workdir`` (use a scratch directory) and is deleted
at the end unless ``--keep-dump``. Encryption is NOT performed by this drill (no
encryption tool is available in the local toolchain); production backups must be
encrypted by the managed provider or with ``age``/``gpg`` - see BACKUP_AND_RECOVERY.md.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))


def _admin():
    url = make_url(os.environ["COURIER_DATABASE_URL"])
    if url.host not in {"127.0.0.1", "localhost"}:
        sys.exit("Refusing: drill only runs against the local Compose server")
    return url


def _conn(url, db=None):
    return psycopg.connect(host=url.host, port=url.port, user=url.username, password=url.password,
                           dbname=db or url.database, autocommit=True)


def _compose(args: list[str], *, stdin=None, stdout=None) -> None:
    env = dict(os.environ)
    subprocess.run(["docker", "compose", "exec", "-T", "postgres", *args], cwd=ROOT, stdin=stdin, stdout=stdout,
                   check=True, env=env)


def _fingerprint(url, db: str) -> dict[str, tuple[int, str]]:
    out = {}
    with _conn(url, db) as conn:
        tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1")]
        for t in tables:
            row = conn.execute(sql.SQL("SELECT count(*), coalesce(md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))), '') "
                                       "FROM {} x").format(sql.Identifier(t))).fetchone()
            out[t] = (int(row[0]), row[1])
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--report")
    parser.add_argument("--keep-dump", action="store_true")
    args = parser.parse_args()
    admin = _admin()
    suffix = uuid.uuid4().hex[:10]
    src, dst = f"mini_courier_test_drill_{suffix}", f"mini_courier_test_drill_{suffix}_restore"
    work = Path(args.workdir)
    work.mkdir(parents=True, exist_ok=True)
    dump = work / f"{src}.dump"
    timings: dict[str, float] = {}
    results: dict[str, object] = {}
    import db_roles  # noqa: E402

    def timed(name):
        class T:
            def __enter__(self):
                self.t = time.perf_counter()

            def __exit__(self, *exc):
                timings[name] = round(time.perf_counter() - self.t, 2)
        return T()

    try:
        with timed("create_and_migrate"):
            with _conn(admin) as c:
                c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(src)))
            owner_url = admin.set(database=src)
            env = dict(os.environ, COURIER_DATABASE_URL=owner_url.render_as_string(hide_password=False), APP_ENV="test")
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT / "backend", env=env,
                           check=True, capture_output=True)
            role = f"{src}_app"
            password = uuid.uuid4().hex + uuid.uuid4().hex
            with _conn(admin, src) as c:
                db_roles.create_role(c, role, password)
                db_roles.grant(c, role, src)
            app_url = owner_url.set(username=role, password=password).render_as_string(hide_password=False)

        with timed("seed_via_api"):
            from api_support import ApiUser
            from app.core.settings import AppSettings
            from app.main import create_app
            from app.services.email import CapturingMailer
            app = create_app(settings=AppSettings(environment="test", database_url=app_url,
                                                  object_storage_dir=str(work / "objects")), mailer=CapturingMailer())
            seeded = 0
            for n in range(2):
                user = ApiUser(app)
                user.register(email=f"drill-{n}-{suffix}@example.test", password="drill password 1234",
                              organization_name=f"Drill Org {n} {suffix}")
                user.create_courier()
                user.create_vehicle()
                for _ in range(10):
                    s = user.create_shipment()
                    user.post(f"{user.org}/shipments/{s['id']}/events", {"event_type": "scan", "description": "drill"})
                    seeded += 1
            app.state.database_engine.dispose()
            results["seeded_shipments"] = seeded
        before = _fingerprint(admin, src)

        with timed("pg_dump"):
            with dump.open("wb") as fh:
                _compose(["sh", "-c", f'pg_dump -U "$POSTGRES_USER" -Fc --no-owner --no-privileges -d {src}'], stdout=fh)
        results["dump_bytes"] = dump.stat().st_size
        results["dump_sha256"] = hashlib.sha256(dump.read_bytes()).hexdigest()

        with timed("restore"):
            with _conn(admin) as c:
                c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dst)))
            with dump.open("rb") as fh:
                _compose(["sh", "-c", f'pg_restore -U "$POSTGRES_USER" --no-owner --no-privileges --exit-on-error -d {dst}'],
                         stdin=fh)
            with _conn(admin, dst) as c:       # privileges are environment-specific: re-apply after restore
                db_roles.grant(c, role, dst)

        with timed("verify"):
            after = _fingerprint(admin, dst)
            mismatched = sorted(t for t in before if before[t] != after.get(t))
            results["tables"] = len(before)
            results["rows"] = sum(v[0] for v in before.values())
            results["mismatched_tables"] = mismatched
            with _conn(admin, dst) as c:
                results["revision"] = c.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                results["rls_tables"] = c.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                                                  "WHERE n.nspname='public' AND c.relrowsecurity").fetchone()[0]
                results["policies"] = c.execute("SELECT count(*) FROM pg_policies WHERE schemaname='public'").fetchone()[0]
                results["security_definer_functions"] = c.execute(
                    "SELECT count(*) FROM pg_proc WHERE prosecdef AND proname LIKE 'courier_%'").fetchone()[0]
            from starlette.testclient import TestClient
            restored_url = make_url(app_url).set(database=dst).render_as_string(hide_password=False)
            app = create_app(settings=AppSettings(environment="test", database_url=restored_url), mailer=CapturingMailer())
            with TestClient(app) as client:
                results["ready"] = client.get("/api/v1/health/ready").status_code
                results["login_after_restore"] = client.post("/api/v1/auth/login", json={
                    "email": f"drill-0-{suffix}@example.test", "password": "drill password 1234"}).status_code
            app.state.database_engine.dispose()
    finally:
        with _conn(admin) as c:
            for db in (src, dst):
                c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db)))
            c.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(f"{src}_app")))
        if dump.exists() and not args.keep_dump:
            dump.unlink()
    ok = (not results.get("mismatched_tables") and results.get("ready") == 200
          and results.get("login_after_restore") == 200)
    total = round(sum(timings.values()), 2)
    lines = [f"- {k}: {v}" for k, v in results.items()] + [f"- time {k}: {v} s" for k, v in timings.items()]
    print("\n".join(lines))
    print(f"DRILL {'PASSED' if ok else 'FAILED'} (total {total} s; restore+verify "
          f"{round(timings.get('restore', 0) + timings.get('verify', 0), 2)} s)")
    if args.report:
        Path(args.report).write_text(
            f"# Backup/restore drill result\n\nExecuted {time.strftime('%Y-%m-%d %H:%M:%S %Z')} by "
            "`scripts/backup_restore_drill.py` against disposable local PostgreSQL 17 databases "
            "(the development database was not touched).\n\n" + "\n".join(lines) +
            f"\n\n**Result: {'PASSED' if ok else 'FAILED'}** - total {total} s.\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
