import json
from collections.abc import Iterator
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from capsule.database import Connection
from capsule.ingest.archive import ObjectArchive
from capsule.ingest.pipeline import Ingester
from capsule.ingest.readers import FileReader
from capsule.privacy import Vault
from capsule.settings import object_client
from capsule.signing import Signer
from tests.ingest.helpers import CUSTOMERS, MemoryArchive, customer

pytestmark = [pytest.mark.database, pytest.mark.objects]


@pytest.fixture(scope="module")
def archive() -> ObjectArchive:
    archive = ObjectArchive(
        object_client(), batches="capsule-test-batches", unreadable="capsule-test-unreadable"
    )
    archive.prepare()
    archive.prepare()
    return archive


def test_a_saved_batch_cannot_be_removed(archive: ObjectArchive) -> None:
    batch = uuid4().bytes  # A batch left by an earlier run may have outlived its lock.
    name = archive.save_batch(batch)
    assert archive.save_batch(batch) == name
    versions = archive.client.list_object_versions(Bucket=archive.batches, Prefix=name)["Versions"]
    assert len(versions) == 1
    with pytest.raises(ClientError, match=r"AccessDenied|Access Denied"):
        archive.client.delete_object(
            Bucket=archive.batches, Key=name, VersionId=versions[0]["VersionId"]
        )
    assert archive.read_batch(name) == batch


def test_the_lock_lasts_as_long_as_asked() -> None:
    client, bucket = object_client(), "capsule-test-kept"
    ObjectArchive(client, bucket, "capsule-test-unreadable", keep_batches_days=30).prepare()
    rule = client.get_object_lock_configuration(Bucket=bucket)["ObjectLockConfiguration"]["Rule"]
    assert rule["DefaultRetention"] == {"Mode": "COMPLIANCE", "Days": 30}


def test_an_overwritten_batch_is_noticed(archive: ObjectArchive) -> None:
    name = archive.save_batch(uuid4().bytes)
    archive.client.put_object(Bucket=archive.batches, Key=name, Body=b"something else")
    with pytest.raises(ValueError, match="was changed"):
        archive.read_batch(name)


@pytest.fixture
def drops() -> Iterator[str]:
    client, bucket = object_client(), f"drops-{uuid4().hex[:12]}"
    client.create_bucket(Bucket=bucket)
    yield bucket
    for item in client.list_objects_v2(Bucket=bucket).get("Contents", []):
        client.delete_object(Bucket=bucket, Key=item["Key"])
    client.delete_bucket(Bucket=bucket)


def test_daily_files_are_read_once_per_version(
    connection: Connection, signer: Signer, drops: str
) -> None:
    client = object_client()
    vault = Vault(Vault.new_master_key())
    ingester = Ingester(connection, MemoryArchive(), vault, signer, uuid4())
    reader = FileReader(client, drops, ingester, {CUSTOMERS.name: CUSTOMERS}, batch_size=2)

    def drop(name: str, *numbers: int) -> None:
        lines = [json.dumps(customer(profile_id=f"p{number}")) for number in numbers]
        client.put_object(Bucket=drops, Key=name, Body="\n".join(lines).encode())

    def stored() -> int:
        row = connection.execute("SELECT count(*) FROM facts").fetchone()
        assert row is not None
        return int(row[0])

    drop("customers/day-1.jsonl", 1, 2, 3)
    drop("unknown/day-1.jsonl", 9)
    assert (reader.read_new(), stored()) == (1, 3)
    assert (reader.read_new(), stored()) == (0, 3)
    drop("customers/day-1.jsonl", 1, 2, 3, 4)
    assert (reader.read_new(), stored()) == (1, 4)
