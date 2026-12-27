import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from capsule.database import Connection, database_url, migrate
from capsule.signing import Signer


@pytest.fixture(scope="session")
def _empty_database() -> Iterator[str]:
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    name = f"capsule_test_{worker}"
    drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
    with psycopg.connect(database_url(), autocommit=True, connect_timeout=5) as admin:
        admin.execute(drop)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        yield make_conninfo(database_url(), dbname=name)
        admin.execute(drop)


@pytest.fixture
def fresh_url(_empty_database: str) -> str:
    """A database holding only the current schema, for tests that commit."""
    with psycopg.connect(_empty_database, autocommit=True) as connection:
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")
        migrate(connection)
    return _empty_database


@pytest.fixture
def connection(fresh_url: str) -> Iterator[Connection]:
    with psycopg.connect(fresh_url, autocommit=True) as connection:
        yield connection


@pytest.fixture(scope="session")
def signer() -> Signer:
    return Signer.generate()
