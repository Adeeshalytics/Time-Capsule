from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from capsule.database import Connection
from capsule.demo import NotLoaded, load_phase
from capsule.ingest.pipeline import Ingester
from capsule.privacy import Vault
from capsule.signing import Signer
from tests.ingest.helpers import SOURCES, MemoryArchive

pytestmark = pytest.mark.database


def test_the_sample_is_moved_to_the_present_once(connection: Connection, signer: Signer) -> None:
    vault = Vault(Vault.new_master_key())
    ingester = Ingester(connection, MemoryArchive(), vault, signer, uuid4())
    folder = Path("samples")
    with pytest.raises(NotLoaded):
        load_phase(connection, ingester, SOURCES, folder, "after")
    assert load_phase(connection, ingester, SOURCES, folder, "before") == 4306
    newest = connection.execute("SELECT max(happened_at) FROM facts").fetchone()
    assert newest is not None
    assert timedelta(0) < datetime.now(UTC) - newest[0] < timedelta(minutes=10)
    assert load_phase(connection, ingester, SOURCES, folder, "before") == 0
    assert load_phase(connection, ingester, SOURCES, folder, "after") == 80
