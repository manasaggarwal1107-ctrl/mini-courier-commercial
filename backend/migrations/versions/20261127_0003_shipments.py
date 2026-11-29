"""Shipments, addresses, parcels and append-only shipment events.

Revision ID: 20261127_0003
Revises: 20261127_0002
"""
from alembic import op
import sqlalchemy as sa

revision = "20261127_0003"
down_revision = "20261127_0002"
branch_labels = None
depends_on = None

STATUSES = ("('draft', 'created', 'awaiting_pickup', 'picked_up', 'at_facility', 'in_transit', "
            "'out_for_delivery', 'delivered', 'delivery_failed', 'returned', 'cancelled')")


def _timestamps():
    return [sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def _org(table: str):
    return sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT",
                                   name=f"fk_{table}_organization")


APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION courier_append_only() RETURNS trigger AS $$
BEGIN
    -- Allow only the ON DELETE SET NULL of the actor reference; history itself is immutable.
    IF TG_OP = 'UPDATE' AND (to_jsonb(NEW) - 'actor_user_id') = (to_jsonb(OLD) - 'actor_user_id')
       AND NEW.actor_user_id IS NULL THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.create_table("addresses",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("contact_name", sa.String(120), nullable=False), sa.Column("company", sa.String(120)),
        sa.Column("phone", sa.String(32)), sa.Column("email", sa.String(254)),
        sa.Column("line1", sa.String(200), nullable=False), sa.Column("line2", sa.String(200)),
        sa.Column("city", sa.String(100), nullable=False), sa.Column("region", sa.String(100)),
        sa.Column("postal_code", sa.String(20)), sa.Column("country_code", sa.String(2), nullable=False),
        sa.Column("latitude", sa.Numeric(9, 6)), sa.Column("longitude", sa.Numeric(9, 6)), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_addresses"), _org("addresses"),
        sa.UniqueConstraint("organization_id", "id", name="uq_addresses_org_id"),
        sa.CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_addresses_latitude"),
        sa.CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_addresses_longitude"),
        sa.CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="ck_addresses_coordinates_pair"),
        sa.CheckConstraint("length(country_code) = 2", name="ck_addresses_country_code"))
    op.create_index("ix_addresses_org_postal", "addresses", ["organization_id", "postal_code"])

    op.create_table("shipments",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("tracking_number", sa.String(24), nullable=False), sa.Column("reference", sa.String(64)),
        sa.Column("sender_address_id", sa.Uuid(), nullable=False), sa.Column("recipient_address_id", sa.Uuid(), nullable=False),
        sa.Column("service_type", sa.String(16), nullable=False), sa.Column("priority", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False), sa.Column("declared_value_minor", sa.BigInteger()),
        sa.Column("currency", sa.String(3), server_default="INR", nullable=False),
        sa.Column("delivery_instructions", sa.String(1000)),
        sa.Column("expected_pickup_at", sa.DateTime(timezone=True)), sa.Column("expected_delivery_at", sa.DateTime(timezone=True)),
        sa.Column("picked_up_at", sa.DateTime(timezone=True)), sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)), sa.Column("cancellation_reason", sa.String(500)),
        sa.Column("created_by_user_id", sa.Uuid()), sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_shipments"), _org("shipments"),
        sa.UniqueConstraint("tracking_number", name="uq_shipments_tracking_number"),
        sa.UniqueConstraint("organization_id", "id", name="uq_shipments_org_id"),
        sa.CheckConstraint(f"status IN {STATUSES}", name="ck_shipments_status"),
        sa.CheckConstraint("service_type IN ('standard', 'express', 'same_day', 'economy')", name="ck_shipments_service_type"),
        sa.CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_shipments_priority"),
        sa.CheckConstraint("declared_value_minor IS NULL OR declared_value_minor >= 0", name="ck_shipments_declared_value"),
        sa.CheckConstraint("length(currency) = 3", name="ck_shipments_currency"),
        sa.CheckConstraint("version > 0", name="ck_shipments_version"),
        sa.ForeignKeyConstraint(["organization_id", "sender_address_id"], ["addresses.organization_id", "addresses.id"],
                                ondelete="RESTRICT", name="fk_shipments_sender_address"),
        sa.ForeignKeyConstraint(["organization_id", "recipient_address_id"], ["addresses.organization_id", "addresses.id"],
                                ondelete="RESTRICT", name="fk_shipments_recipient_address"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_shipments_created_by"))
    op.create_index("ix_shipments_org_status_created", "shipments", ["organization_id", "status", "created_at"])
    op.create_index("ix_shipments_org_created", "shipments", ["organization_id", "created_at"])
    op.create_index("ix_shipments_org_reference", "shipments", ["organization_id", "reference"])
    op.create_index("ix_shipments_org_expected_delivery", "shipments", ["organization_id", "expected_delivery_at"])

    op.create_table("shipment_parcels",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("shipment_id", sa.Uuid(), nullable=False), sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("package_type", sa.String(16), nullable=False), sa.Column("description", sa.String(300)),
        sa.Column("weight_g", sa.Integer(), nullable=False), sa.Column("length_mm", sa.Integer()),
        sa.Column("width_mm", sa.Integer()), sa.Column("height_mm", sa.Integer()),
        sa.Column("fragile", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("handling_instructions", sa.String(500)), sa.Column("declared_value_minor", sa.BigInteger()),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_shipment_parcels"), _org("shipment_parcels"),
        sa.UniqueConstraint("shipment_id", "sequence", name="uq_shipment_parcels_sequence"),
        sa.CheckConstraint("package_type IN ('envelope', 'box', 'pallet', 'tube', 'bag', 'other')", name="ck_shipment_parcels_package_type"),
        sa.CheckConstraint("weight_g BETWEEN 1 AND 2000000", name="ck_shipment_parcels_weight"),
        sa.CheckConstraint("(length_mm IS NULL OR length_mm BETWEEN 1 AND 20000) AND "
                           "(width_mm IS NULL OR width_mm BETWEEN 1 AND 20000) AND "
                           "(height_mm IS NULL OR height_mm BETWEEN 1 AND 20000)", name="ck_shipment_parcels_dimensions"),
        sa.CheckConstraint("declared_value_minor IS NULL OR declared_value_minor >= 0", name="ck_shipment_parcels_value"),
        sa.CheckConstraint("sequence > 0", name="ck_shipment_parcels_sequence"),
        sa.ForeignKeyConstraint(["organization_id", "shipment_id"], ["shipments.organization_id", "shipments.id"],
                                ondelete="CASCADE", name="fk_shipment_parcels_shipment"))
    op.create_index("ix_shipment_parcels_org_shipment", "shipment_parcels", ["organization_id", "shipment_id"])

    op.create_table("shipment_events",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("shipment_id", sa.Uuid(), nullable=False), sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("status_from", sa.String(24)), sa.Column("status_to", sa.String(24)),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("location_text", sa.String(200)), sa.Column("latitude", sa.Numeric(9, 6)),
        sa.Column("longitude", sa.Numeric(9, 6)), sa.Column("description", sa.String(500)),
        sa.Column("actor_user_id", sa.Uuid()), sa.Column("source", sa.String(16), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_shipment_events"), _org("shipment_events"),
        sa.CheckConstraint("source IN ('user', 'system', 'courier', 'integration')", name="ck_shipment_events_source"),
        sa.CheckConstraint(f"status_to IS NULL OR status_to IN {STATUSES}", name="ck_shipment_events_status_to"),
        sa.CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_shipment_events_latitude"),
        sa.CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_shipment_events_longitude"),
        sa.ForeignKeyConstraint(["organization_id", "shipment_id"], ["shipments.organization_id", "shipments.id"],
                                ondelete="RESTRICT", name="fk_shipment_events_shipment"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL", name="fk_shipment_events_actor"))
    op.create_index("ix_shipment_events_org_shipment_time", "shipment_events", ["organization_id", "shipment_id", "occurred_at"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute(APPEND_ONLY_FUNCTION)
        for table in ("shipment_events", "audit_events"):
            op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                       f"FOR EACH ROW EXECUTE FUNCTION courier_append_only()")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in ("shipment_events", "audit_events"):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON {table}")
        op.execute("DROP FUNCTION IF EXISTS courier_append_only()")
    for table in ("shipment_events", "shipment_parcels", "shipments", "addresses"):
        op.drop_table(table)
