"""Identity, organizations, memberships, auth sessions, audit log; tenant-scope planning tables.

Legacy data strategy: if any Phase 02 planning rows exist, they are assigned to ONE
newly created organization with status ``legacy_quarantine`` and no members. Nobody
can read it until a platform operator explicitly claims it with
``scripts/claim_legacy_workspace.py``. Nothing is deleted and nothing is attached to
an arbitrary customer.

Revision ID: 20261127_0002
Revises: 20261127_0001
"""
import uuid

from alembic import op
import sqlalchemy as sa

revision = "20261127_0002"
down_revision = "20261127_0001"
branch_labels = None
depends_on = None

ROLES = "('owner', 'admin', 'operations_manager', 'dispatcher', 'courier', 'finance_manager', 'viewer')"
PLANNING_TABLES = ("locations", "roads", "parcels", "optimization_runs", "benchmark_runs")


def _timestamps():
    return [sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def _create_identity_tables() -> None:
    op.create_table("organizations",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("name", sa.String(120), nullable=False),
        sa.Column("slug", sa.String(63), nullable=False),
        sa.Column("status", sa.String(24), server_default="active", nullable=False),
        sa.Column("contact_email", sa.String(254)), sa.Column("contact_phone", sa.String(32)),
        sa.Column("country_code", sa.String(2)),
        sa.Column("timezone", sa.String(64), server_default="UTC", nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_organizations"),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
        sa.CheckConstraint("status IN ('active', 'suspended', 'archived', 'legacy_quarantine')", name="ck_organizations_status"),
        sa.CheckConstraint("length(slug) BETWEEN 3 AND 63", name="ck_organizations_slug_length"))
    op.create_index("ix_organizations_status", "organizations", ["status"])

    op.create_table("users",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("email", sa.String(254), nullable=False),
        sa.Column("full_name", sa.String(120), nullable=False), sa.Column("password_hash", sa.String(255)),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("email_verified_at", sa.DateTime(timezone=True)), sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("password_changed_at", sa.DateTime(timezone=True)),
        sa.Column("is_platform_admin", sa.Boolean(), server_default=sa.false(), nullable=False), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_users"), sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint("email = lower(email)", name="ck_users_email_lowercase"),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_users_status"))

    op.create_table("organization_memberships",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False), sa.Column("role", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("invited_by_user_id", sa.Uuid()), sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by_user_id", sa.Uuid()), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_organization_memberships"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_memberships_org_user"),
        sa.CheckConstraint(f"role IN {ROLES}", name="ck_memberships_role"),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_memberships_status"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT", name="fk_memberships_organization"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="fk_memberships_user"),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_memberships_invited_by"),
        sa.ForeignKeyConstraint(["revoked_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_memberships_revoked_by"))
    op.create_index("ix_memberships_user_status", "organization_memberships", ["user_id", "status"])
    op.create_index("ix_memberships_org_status", "organization_memberships", ["organization_id", "status"])

    op.create_table("organization_invitations",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(254), nullable=False), sa.Column("role", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False), sa.Column("invited_by_user_id", sa.Uuid()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)), sa.Column("accepted_by_user_id", sa.Uuid()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_organization_invitations"),
        sa.UniqueConstraint("token_hash", name="uq_invitations_token_hash"),
        sa.CheckConstraint(f"role IN {ROLES}", name="ck_invitations_role"),
        sa.CheckConstraint("email = lower(email)", name="ck_invitations_email_lowercase"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT", name="fk_invitations_organization"),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_invitations_invited_by"),
        sa.ForeignKeyConstraint(["accepted_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_invitations_accepted_by"))
    op.create_index("ix_invitations_org_email", "organization_invitations", ["organization_id", "email"])

    op.create_table("auth_sessions",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)), sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoke_reason", sa.String(40)), sa.Column("user_agent", sa.String(255)),
        sa.Column("ip_address", sa.String(64)), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_auth_sessions"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="fk_auth_sessions_user"))
    op.create_index("ix_auth_sessions_user", "auth_sessions", ["user_id", "revoked_at"])

    op.create_table("auth_refresh_tokens",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_auth_refresh_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_hash"),
        sa.ForeignKeyConstraint(["session_id"], ["auth_sessions.id"], ondelete="CASCADE", name="fk_refresh_tokens_session"))
    op.create_index("ix_refresh_tokens_session", "auth_refresh_tokens", ["session_id"])

    op.create_table("auth_action_tokens",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False), sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_auth_action_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_action_tokens_hash"),
        sa.CheckConstraint("purpose IN ('password_reset', 'email_verification')", name="ck_action_tokens_purpose"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="fk_action_tokens_user"))
    op.create_index("ix_action_tokens_user_purpose", "auth_action_tokens", ["user_id", "purpose"])

    op.create_table("audit_events",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid()),
        sa.Column("actor_user_id", sa.Uuid()), sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_type", sa.String(40)), sa.Column("target_id", sa.String(64)),
        sa.Column("details", sa.JSON(), nullable=False), sa.Column("ip_address", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_audit_events"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT", name="fk_audit_events_organization"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL", name="fk_audit_events_actor"))
    op.create_index("ix_audit_events_org_created", "audit_events", ["organization_id", "created_at"])
    op.create_index("ix_audit_events_actor_created", "audit_events", ["actor_user_id", "created_at"])


def _legacy_organization(bind) -> uuid.UUID | None:
    has_rows = any(bind.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first()
                   for table in (*PLANNING_TABLES, "planner_settings"))
    if not has_rows:
        return None
    org_id = uuid.uuid4()
    organizations = sa.table("organizations", sa.column("id", sa.Uuid()), sa.column("name", sa.String()),
                             sa.column("slug", sa.String()), sa.column("status", sa.String()),
                             sa.column("timezone", sa.String()), sa.column("settings", sa.JSON()))
    bind.execute(organizations.insert().values(
        id=org_id, name="Legacy workspace (unassigned)", slug=f"legacy-unassigned-{org_id.hex[:8]}",
        status="legacy_quarantine", timezone="UTC", settings={"migrated_from": "20261127_0001"}))
    return org_id


def upgrade() -> None:
    _create_identity_tables()
    bind = op.get_bind()
    legacy_org = _legacy_organization(bind)

    for table in PLANNING_TABLES:
        op.add_column(table, sa.Column("organization_id", sa.Uuid(), nullable=True))
        if legacy_org is not None:
            target = sa.table(table, sa.column("organization_id", sa.Uuid()))
            bind.execute(target.update().values(organization_id=legacy_org))

    with op.batch_alter_table("locations") as batch:
        batch.alter_column("organization_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_constraint("uq_locations_name", type_="unique")
        batch.create_unique_constraint("uq_locations_org_name", ["organization_id", "name"])
        batch.create_unique_constraint("uq_locations_org_id", ["organization_id", "id"])
        batch.create_foreign_key("fk_locations_organization", "organizations", ["organization_id"], ["id"], ondelete="RESTRICT")

    with op.batch_alter_table("roads") as batch:
        batch.alter_column("organization_id", existing_type=sa.Uuid(), nullable=False)
        batch.create_foreign_key("fk_roads_organization", "organizations", ["organization_id"], ["id"], ondelete="RESTRICT")
        batch.create_foreign_key("fk_roads_org_location_a", "locations", ["organization_id", "location_a_id"],
                                 ["organization_id", "id"], ondelete="CASCADE")
        batch.create_foreign_key("fk_roads_org_location_b", "locations", ["organization_id", "location_b_id"],
                                 ["organization_id", "id"], ondelete="CASCADE")
    op.create_index("ix_roads_organization", "roads", ["organization_id"])

    with op.batch_alter_table("parcels") as batch:
        batch.alter_column("organization_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_constraint("uq_parcels_code_workspace", type_="unique")
        batch.create_unique_constraint("uq_parcels_org_code", ["organization_id", "parcel_code"])
        batch.create_foreign_key("fk_parcels_organization", "organizations", ["organization_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_parcels_org_status_deadline", "parcels", ["organization_id", "status", "deadline"])

    for table, index in (("optimization_runs", "ix_optimization_runs_org_current"),
                         ("benchmark_runs", "ix_benchmark_runs_org_current")):
        with op.batch_alter_table(table) as batch:
            batch.alter_column("organization_id", existing_type=sa.Uuid(), nullable=False)
            batch.create_foreign_key(f"fk_{table}_organization", "organizations", ["organization_id"], ["id"], ondelete="RESTRICT")
        op.create_index(index, table, ["organization_id", "is_current", "created_at"])

    # planner_settings: singleton row -> one row per organization (copy, then swap tables).
    op.create_table("planner_settings_org",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("capacity_kg", sa.Integer(), server_default="120", nullable=False),
        sa.Column("depot_name", sa.String(60), server_default="Depot", nullable=False),
        sa.Column("depot_location_id", sa.Uuid(), nullable=True),
        sa.Column("dispatch_time", sa.DateTime(timezone=False), server_default="2026-12-01 09:00:00", nullable=False),
        sa.Column("speed_kmph", sa.Numeric(7, 3), server_default="30", nullable=False),
        sa.Column("service_minutes", sa.Integer(), server_default="5", nullable=False), *_timestamps(),
        sa.CheckConstraint("capacity_kg BETWEEN 0 AND 100000", name="ck_planner_capacity_range"),
        sa.CheckConstraint("speed_kmph > 0 AND speed_kmph <= 200", name="ck_planner_speed_range"),
        sa.CheckConstraint("service_minutes BETWEEN 0 AND 240", name="ck_planner_service_range"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT", name="fk_planner_settings_organization"),
        sa.ForeignKeyConstraint(["depot_location_id"], ["locations.id"], ondelete="SET NULL", name="fk_planner_settings_depot"),
        sa.PrimaryKeyConstraint("organization_id", name="pk_planner_settings_org"))
    if legacy_org is not None:
        bind.execute(sa.text(
            "INSERT INTO planner_settings_org (organization_id, capacity_kg, depot_name, depot_location_id, "
            "dispatch_time, speed_kmph, service_minutes, created_at, updated_at) "
            "SELECT :org, capacity_kg, depot_name, depot_location_id, dispatch_time, speed_kmph, service_minutes, "
            "created_at, updated_at FROM planner_settings").bindparams(sa.bindparam("org", legacy_org, type_=sa.Uuid())))
    op.drop_table("planner_settings")
    op.rename_table("planner_settings_org", "planner_settings")


def downgrade() -> None:
    bind = op.get_bind()
    owners = set()
    for table in (*PLANNING_TABLES, "planner_settings"):
        owners.update(row[0] for row in bind.execute(sa.text(f"SELECT DISTINCT organization_id FROM {table}")))
    if len(owners) > 1:
        raise RuntimeError("Refusing to downgrade: planning data belongs to more than one organization and "
                           "the Phase 02 single-workspace schema cannot represent it without data loss")

    op.create_table("planner_settings_singleton",
        sa.Column("singleton_key", sa.String(16), nullable=False),
        sa.Column("capacity_kg", sa.Integer(), server_default="120", nullable=False),
        sa.Column("depot_name", sa.String(60), server_default="Depot", nullable=False),
        sa.Column("depot_location_id", sa.Uuid(), nullable=True),
        sa.Column("dispatch_time", sa.DateTime(timezone=False), server_default="2026-12-01 09:00:00", nullable=False),
        sa.Column("speed_kmph", sa.Numeric(7, 3), server_default="30", nullable=False),
        sa.Column("service_minutes", sa.Integer(), server_default="5", nullable=False), *_timestamps(),
        sa.CheckConstraint("singleton_key = 'default'", name="ck_planner_settings_singleton"),
        sa.CheckConstraint("capacity_kg BETWEEN 0 AND 100000", name="ck_planner_capacity_range"),
        sa.CheckConstraint("speed_kmph > 0 AND speed_kmph <= 200", name="ck_planner_speed_range"),
        sa.CheckConstraint("service_minutes BETWEEN 0 AND 240", name="ck_planner_service_range"),
        sa.ForeignKeyConstraint(["depot_location_id"], ["locations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("singleton_key", name="pk_planner_settings_singleton"))
    bind.execute(sa.text(
        "INSERT INTO planner_settings_singleton (singleton_key, capacity_kg, depot_name, depot_location_id, "
        "dispatch_time, speed_kmph, service_minutes, created_at, updated_at) "
        "SELECT 'default', capacity_kg, depot_name, depot_location_id, dispatch_time, speed_kmph, service_minutes, "
        "created_at, updated_at FROM planner_settings"))
    op.drop_table("planner_settings")
    op.rename_table("planner_settings_singleton", "planner_settings")

    for table, index in (("optimization_runs", "ix_optimization_runs_org_current"),
                         ("benchmark_runs", "ix_benchmark_runs_org_current")):
        op.drop_index(index, table_name=table)
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"fk_{table}_organization", type_="foreignkey")
            batch.drop_column("organization_id")

    op.drop_index("ix_parcels_org_status_deadline", table_name="parcels")
    with op.batch_alter_table("parcels") as batch:
        batch.drop_constraint("fk_parcels_organization", type_="foreignkey")
        batch.drop_constraint("uq_parcels_org_code", type_="unique")
        batch.create_unique_constraint("uq_parcels_code_workspace", ["parcel_code"])
        batch.drop_column("organization_id")

    op.drop_index("ix_roads_organization", table_name="roads")
    with op.batch_alter_table("roads") as batch:
        batch.drop_constraint("fk_roads_org_location_a", type_="foreignkey")
        batch.drop_constraint("fk_roads_org_location_b", type_="foreignkey")
        batch.drop_constraint("fk_roads_organization", type_="foreignkey")
        batch.drop_column("organization_id")

    with op.batch_alter_table("locations") as batch:
        batch.drop_constraint("fk_locations_organization", type_="foreignkey")
        batch.drop_constraint("uq_locations_org_id", type_="unique")
        batch.drop_constraint("uq_locations_org_name", type_="unique")
        batch.create_unique_constraint("uq_locations_name", ["name"])
        batch.drop_column("organization_id")

    for table in ("audit_events", "auth_action_tokens", "auth_refresh_tokens", "auth_sessions",
                  "organization_invitations", "organization_memberships", "users", "organizations"):
        op.drop_table(table)
