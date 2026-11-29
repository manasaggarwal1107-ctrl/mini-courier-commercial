import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from api_support import ApiUser  # noqa: E402


def _migrate(url: str) -> None:
    from alembic import command
    from alembic.config import Config
    old_url, old_env = os.environ.get("COURIER_DATABASE_URL"), os.environ.get("APP_ENV")
    os.environ["COURIER_DATABASE_URL"], os.environ["APP_ENV"] = url, "test"
    try:
        command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    finally:
        for key, value in (("COURIER_DATABASE_URL", old_url), ("APP_ENV", old_env)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture(scope="session")
def database_url(tmp_path_factory) -> str:
    """A fully migrated database shared by the commercial API tests.

    PostgreSQL when COURIER_TEST_DATABASE_URL points at a generated disposable
    database (scripts/run-postgres-tests.ps1 migrates it); otherwise a SQLite file
    migrated through the real Alembic chain. Tests isolate themselves by creating
    their own organizations and users, which also exercises tenant isolation.
    """
    pg = os.getenv("COURIER_TEST_DATABASE_URL")
    if pg:
        return pg
    url = f"sqlite+pysqlite:///{tmp_path_factory.mktemp('commercial') / 'api.sqlite3'}"
    _migrate(url)
    return url


@pytest.fixture
def is_postgres(database_url) -> bool:
    return database_url.startswith("postgresql")


@pytest.fixture
def app(database_url, tmp_path):
    from app.core.settings import AppSettings
    from app.main import create_app
    from app.services.email import CapturingMailer
    application = create_app(settings=AppSettings(environment="test", database_url=database_url,
                                                  object_storage_dir=str(tmp_path / "objects")),
                             mailer=CapturingMailer())
    yield application
    application.state.database_engine.dispose()


@pytest.fixture
def mailer(app):
    return app.state.services.mailer


@pytest.fixture
def make_user(app):
    """Factory: register a user (optionally with a new organization) and return a logged-in client."""
    def factory(org_name: str | None = "Org", *, email: str | None = None, password: str = "correct horse battery 9"):
        user = ApiUser(app)
        user.register(email=email or f"user-{uuid.uuid4().hex[:10]}@example.com", password=password,
                      organization_name=f"{org_name} {uuid.uuid4().hex[:6]}" if org_name else None)
        return user
    return factory
