# Install and Run

The application requires a local PostgreSQL database and an explicitly applied Alembic migration. Follow the current [Local Development Guide](development/LOCAL_DEVELOPMENT.md) for Python, Docker Compose, configuration, migrations, backend start, tests, and sample-data import.

`start.ps1` starts the app after `.env` has been configured, PostgreSQL is running, and migrations are current. It does not provision PostgreSQL or run migrations automatically. Since Wave 1 every business and planner screen requires sign-in and an organization membership; the old login-free workflow no longer exists.

The earlier one-command instructions used JSON file persistence and are obsolete. The normal app no longer initializes or seeds state from JSON. Existing `sample_data/` files remain available for explicit local import.
