from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.db.base import Base
from app.db import models  # noqa: F401 - register all mapped tables on Base.metadata

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# PostgreSQL-only constraints created by revision 20261129_0011 (column-list ON DELETE SET NULL,
# which the SQLite-compatible ORM models cannot declare). Autogenerate must never drop them.
POSTGRES_ONLY_CONSTRAINTS = {"fk_parcels_org_destination_location", "fk_planner_settings_org_depot_location"}


def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "foreign_key_constraint" and reflected and name in POSTGRES_ONLY_CONSTRAINTS)


def database_url() -> str:
    value = os.getenv("COURIER_DATABASE_URL")
    if not value:
        raise RuntimeError("Set COURIER_DATABASE_URL before running Alembic; migration target is never inferred")
    return value


def run_migrations_offline() -> None:
    context.configure(url=database_url(), target_metadata=target_metadata,
                      literal_binds=True, dialect_opts={"paramstyle": "named"},
                      compare_type=True, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = database_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata,
                          compare_type=True, render_as_batch=False, include_object=include_object)
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
