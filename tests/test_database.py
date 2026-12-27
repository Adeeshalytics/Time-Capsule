import os

import psycopg
import pytest

DEFAULT_URL = "postgresql://capsule:capsule@127.0.0.1:5434/capsule"


@pytest.mark.database
def test_database_supports_vectors() -> None:
    url = os.environ.get("CAPSULE_DATABASE_URL", DEFAULT_URL)
    with psycopg.connect(url, connect_timeout=5) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        row = connection.execute("SELECT '[0,0]'::vector <-> '[3,4]'::vector").fetchone()
        connection.rollback()
    assert row == (5.0,)
