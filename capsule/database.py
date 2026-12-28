import os
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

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


def allow_login(connection: Connection, url: str) -> None:
    """Let this address's user in, with only the rights the application needs."""
    found = conninfo_to_dict(url)
    user, password = str(found["user"]), str(found["password"])
    name = sql.Identifier(user)
    row = connection.execute(
        "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = %s", [user]
    ).fetchone()
    if row and row[0]:
        raise ValueError(f"{user} is an administrator, so it cannot be the application's login")
    verb = "ALTER" if row else "CREATE"
    connection.execute(
        sql.SQL("{} ROLE {} LOGIN PASSWORD {}").format(sql.SQL(verb), name, sql.Literal(password))
    )
    connection.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(APP_ROLE), name))


def _files() -> list[Traversable]:
    found = resources.files("capsule.migrations").iterdir()
    return sorted((f for f in found if f.name.endswith(".sql")), key=lambda f: f.name)


def up_to_date(connection: Connection) -> bool:
    done = {row[0] for row in connection.execute("SELECT name FROM migrations")}
    return all(file.name in done for file in _files())


def migrate(connection: Connection) -> list[str]:
    """Apply migrations that have not run yet, in name order, and return their names."""
    files = _files()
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
