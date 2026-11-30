"""Helpers for the local zero-budget scripts (scripts/local-*.ps1). Never prints secrets.

    python scripts/local_env.py check-head
        Compare the database revision (owner URL in COURIER_MIGRATION_DATABASE_URL) with the
        Alembic head. Exit 0 = at head, 1 = behind/ahead/unknown. Read-only.
    python scripts/local_env.py runtime-url --role courier_app
        Print the runtime-role URL (same server/database as the owner URL, password from
        COURIER_APP_DB_PASSWORD) for in-process use by the PowerShell scripts. Refuses to
        write to an interactive terminal so the password is never shown on screen.
    python scripts/local_env.py port-free --port 8000
        Exit 0 when nothing listens on 127.0.0.1:<port>.
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def _owner_url() -> str:
    raw = os.environ.get("COURIER_MIGRATION_DATABASE_URL") or os.environ.get("COURIER_DATABASE_URL")
    if not raw:
        sys.exit("COURIER_MIGRATION_DATABASE_URL is not set")
    return raw


def check_head() -> int:
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine

    script = ScriptDirectory.from_config(Config(str(ROOT / "backend" / "alembic.ini")))
    heads = set(script.get_heads())
    engine = create_engine(_owner_url(), connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as conn:
            current = set(MigrationContext.configure(conn).get_current_heads())
    except Exception as exc:  # message would not contain the password, but keep it to the class name
        print(f"database unavailable ({type(exc).__name__})")
        return 1
    finally:
        engine.dispose()
    if current == heads:
        print(f"at head {','.join(sorted(heads))}")
        return 0
    print(f"not at head: database={','.join(sorted(current)) or 'empty'} head={','.join(sorted(heads))}")
    return 1


def runtime_url(role: str) -> int:
    from sqlalchemy.engine import make_url

    if sys.stdout.isatty():
        sys.exit("refusing to print a database URL to an interactive terminal")
    password = os.environ.get("COURIER_APP_DB_PASSWORD") or ""
    if len(password) < 16:
        sys.exit("COURIER_APP_DB_PASSWORD is missing or too short")
    url = make_url(_owner_url()).set(username=role, password=password)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        sys.exit("refusing: the local scripts only target a loopback database")
    sys.stdout.write(url.render_as_string(hide_password=False))
    return 0


def port_free(port: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return 1 if s.connect_ex(("127.0.0.1", port)) == 0 else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-head")
    p = sub.add_parser("runtime-url")
    p.add_argument("--role", required=True)
    p = sub.add_parser("port-free")
    p.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if args.cmd == "check-head":
        return check_head()
    if args.cmd == "runtime-url":
        return runtime_url(args.role)
    return port_free(args.port)


if __name__ == "__main__":
    raise SystemExit(main())
