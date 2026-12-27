import pytest
from botocore.exceptions import ClientError

from capsule.database import Connection
from capsule.settings import object_client
from capsule.signing import Signer
from capsule.verify import ObjectAnchors, anchor, check_anchors

pytestmark = [pytest.mark.database, pytest.mark.objects]


def test_a_deleted_anchor_still_counts(connection: Connection, signer: Signer) -> None:
    client = object_client()
    store = ObjectAnchors(client)
    store.prepare()
    name = anchor(connection, store, signer)
    client.delete_object(Bucket=store.bucket, Key=name)
    assert check_anchors(connection, store, signer.verifier) == (1, [])
    versions = client.list_object_versions(Bucket=store.bucket, Prefix=name)["Versions"]
    with pytest.raises(ClientError, match="AccessDenied"):
        client.delete_object(Bucket=store.bucket, Key=name, VersionId=versions[0]["VersionId"])
