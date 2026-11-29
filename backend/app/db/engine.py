"""SQLAlchemy engine and session lifecycle helpers."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

CURRENT_SCHEMA_REVISION = "20261129_0011"


def build_engine(database_url: str, environment: str) -> Engine:
    if not database_url:
        raise ValueError("COURIER_DATABASE_URL is required; migrations are never run automatically")
    url = make_url(database_url)
    is_sqlite = url.drivername.startswith("sqlite")
    if is_sqlite and environment != "test":
        raise ValueError("SQLite is only supported for isolated tests; use PostgreSQL otherwise")
    if environment == "production" and url.drivername != "postgresql+psycopg":
        raise ValueError("Production requires a PostgreSQL URL using the psycopg 3 driver")
    if url.drivername != "postgresql+psycopg" and not is_sqlite:
        raise ValueError("COURIER_DATABASE_URL must use postgresql+psycopg or test-only sqlite")
    options: dict = {"pool_pre_ping": True}
    if url.drivername.startswith("postgresql"):
        options.update(pool_size=5, max_overflow=5, pool_recycle=1800)
    engine = create_engine(url, **options)
    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False, autoflush=False)


def verify_connection(engine: Engine) -> None:
    """Check connectivity explicitly; this does not create or migrate schema."""
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


def verify_database(engine: Engine) -> None:
    """Require connectivity and the explicitly applied current schema revision."""
    verify_connection(engine)
    with engine.connect() as connection:
        if "alembic_version" not in inspect(connection).get_table_names():
            raise RuntimeError("Database schema is missing; run the documented Alembic upgrade command")
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
        if revision != CURRENT_SCHEMA_REVISION:
            raise RuntimeError("Database schema revision is not current; inspect migrations before starting the app")


@contextmanager
def transaction(sessions: sessionmaker[Session]) -> Iterator[Session]:
    """Yield a transaction-scoped session; context exit commits or rolls back."""
    with sessions.begin() as session:
        yield session
