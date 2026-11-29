"""Operator CLI for platform-level actions that are intentionally NOT exposed over HTTP.

  python scripts/platform_admin.py grant-admin  --email ops@example.com
  python scripts/platform_admin.py revoke-admin --email ops@example.com
  python scripts/platform_admin.py claim-legacy --owner-email owner@example.com --name "Acme Couriers" [--slug acme]

``claim-legacy`` converts the member-less ``legacy_quarantine`` organization created by
migration 20261127_0002 (only when Phase 02 data existed) into an active organization
owned by an existing user. It refuses ambiguous situations instead of guessing.
Targets only the database in COURIER_DATABASE_URL and refuses non-loopback hosts
unless --allow-remote is given explicitly.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.core.settings import AppSettings  # noqa: E402
from app.db.engine import build_engine, build_session_factory, verify_database  # noqa: E402
from app.db.identity import AuditEvent, Organization, OrganizationMembership, User  # noqa: E402


def _sessions(allow_remote: bool):
    settings = AppSettings.from_env()
    if not settings.database_url:
        raise SystemExit("COURIER_DATABASE_URL is required")
    url = make_url(settings.database_url)
    is_local = url.drivername.startswith("sqlite") or url.host in {"localhost", "127.0.0.1", "::1"}
    if not allow_remote and not is_local:
        raise SystemExit("Refusing a non-loopback database without --allow-remote")
    engine = build_engine(settings.database_url, settings.environment)
    verify_database(engine)
    return engine, build_session_factory(engine)


def _audit(session, action: str, org_id=None, **details) -> None:
    session.add(AuditEvent(organization_id=org_id, action=action, details={**details, "via": "platform_admin_cli"},
                           created_at=datetime.now(timezone.utc)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("grant-admin", "revoke-admin"):
        p = sub.add_parser(name)
        p.add_argument("--email", required=True)
    claim = sub.add_parser("claim-legacy")
    claim.add_argument("--owner-email", required=True)
    claim.add_argument("--name", required=True)
    claim.add_argument("--slug")
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()

    engine, sessions = _sessions(args.allow_remote)
    try:
        with sessions.begin() as session:
            if args.command in {"grant-admin", "revoke-admin"}:
                user = session.scalar(select(User).where(User.email == args.email.strip().lower()))
                if user is None:
                    raise SystemExit("No user with that email")
                user.is_platform_admin = args.command == "grant-admin"
                _audit(session, f"platform.{args.command.replace('-', '_')}", target=str(user.id))
                print(f"{args.command}: {user.email}")
                return 0
            legacy = session.scalars(select(Organization).where(Organization.status == "legacy_quarantine")).all()
            if len(legacy) != 1:
                raise SystemExit(f"Expected exactly one legacy_quarantine organization, found {len(legacy)}")
            owner = session.scalar(select(User).where(User.email == args.owner_email.strip().lower()))
            if owner is None or owner.status != "active":
                raise SystemExit("The owner must be an existing active user (register first)")
            org = legacy[0]
            if args.slug:
                if session.scalar(select(Organization.id).where(Organization.slug == args.slug)):
                    raise SystemExit("Slug already taken")
                org.slug = args.slug
            org.name, org.status = args.name, "active"
            session.add(OrganizationMembership(organization_id=org.id, user_id=owner.id, role="owner", status="active"))
            _audit(session, "organization.legacy_claimed", org.id, owner=str(owner.id))
            print(f"Legacy workspace claimed as '{org.name}' ({org.slug}) owned by {owner.email}")
            return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
