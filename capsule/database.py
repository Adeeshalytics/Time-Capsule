import os
from importlib import resources
from typing import Any

import psycopg
from psycopg.conninfo import make_conninfo

DEFAULT_URL = "postgresql://capsule:capsule@127.0.0.1:5434/capsule"

APP_ROLE = "capsule_app"

type Connection = psycopg.Connection[Any]


def database_url() -> str:
    return os.environ.get("CAPSULE_DATABASE_URL", DEFAULT_URL)


def app_url(url: str | None = None) -> str:
    """Connects without the right to change or remove history, for everything except setup."""
    if separate := os.environ.get("CAPSULE_APP_DATABASE_URL"):
        return separate
    return make_conninfo(url or database_url(), options=f"-c role={APP_ROLE}")


def migrate(connection: Connection) -> list[str]:
    """Apply migrations that have not run yet, in name order, and return their names."""
    files = sorted(
        (f for f in resources.files("capsule.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(7203114, 0)")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS migrations"
            " (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in connection.execute("SELECT name FROM migrations")}
        added = [f for f in files if f.name not in done]
        for file in added:
            connection.execute(file.read_text(encoding="utf-8").encode())
            connection.execute("INSERT INTO migrations (name) VALUES (%s)", [file.name])
    return [file.name for file in added]
