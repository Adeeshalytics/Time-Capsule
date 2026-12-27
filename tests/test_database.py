import pytest

from capsule.database import Connection, migrate

pytestmark = pytest.mark.database


def test_database_supports_vectors(connection: Connection) -> None:
    connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
    row = connection.execute("SELECT '[0,0]'::vector <-> '[3,4]'::vector").fetchone()
    assert row == (5.0,)


def test_migrations_run_once(connection: Connection) -> None:
    assert migrate(connection) == []
