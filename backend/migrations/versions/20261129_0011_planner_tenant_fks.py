"""Planner tenant foreign keys and a global tracking-number existence check (full-system audit).

Revision ID: 20261129_0011
Revises: 20261129_0010

* ``parcels.destination_location_id`` and ``planner_settings.depot_location_id`` referenced
  ``locations(id)`` only, so the database itself did not stop a reference to ANOTHER
  organization's location (the application resolves locations by name inside the
  organization, and RLS hides foreign rows, but the schema rule "composite tenant FKs
  everywhere" was not true). This revision adds composite FKs
  ``(organization_id, <col>) -> locations(organization_id, id)`` with
  ``ON DELETE SET NULL (<col>)`` (PostgreSQL 15+ column list, so deleting a location clears
  only the reference, never ``organization_id``). The original single-column FKs are kept
  (identical delete behaviour; the ORM models still declare them for SQLite tests).
* Before adding them it COUNTS existing cross-tenant references and refuses to continue if
  any exist. It never rewrites or deletes data.
* ``courier_tracking_number_exists(text)``: SECURITY DEFINER boolean used by shipment
  creation; under RLS the previous pre-check only looked inside the caller's tenant, so a
  (practically impossible, ~2^-55) collision with another tenant surfaced as a 409 instead
  of a retry. Returns only true/false.

SQLite (isolated tests) has neither RLS nor column-list SET NULL: no-op there.
Downgrade drops exactly what this revision adds.
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "20261129_0011"
down_revision = "20261129_0010"
branch_labels = None
depends_on = None

CHECKS = {
    "parcels": ("destination_location_id", "fk_parcels_org_destination_location"),
    "planner_settings": ("depot_location_id", "fk_planner_settings_org_depot_location"),
}


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table, (column, _name) in CHECKS.items():
        bad = bind.execute(text(
            f"SELECT count(*) FROM {table} t JOIN locations l ON l.id = t.{column} "
            f"WHERE l.organization_id <> t.organization_id")).scalar()
        if bad:
            raise RuntimeError(f"Refusing to migrate: {bad} {table}.{column} value(s) reference another organization's "
                               "location. Investigate before adding the tenant constraint; no data was changed.")
    for table, (column, name) in CHECKS.items():
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY (organization_id, {column}) "
                   f"REFERENCES locations (organization_id, id) ON DELETE SET NULL ({column})")
    op.execute("""
CREATE FUNCTION courier_tracking_number_exists(p_number text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM shipments WHERE tracking_number = p_number)
$$;
REVOKE ALL ON FUNCTION courier_tracking_number_exists(text) FROM PUBLIC;
""")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS courier_tracking_number_exists(text)")
    for table, (_column, name) in CHECKS.items():
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
