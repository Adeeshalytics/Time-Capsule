"""Original batches in S3-compatible storage, named by their hash and locked against change."""

import hashlib
from dataclasses import dataclass
from typing import Any, Protocol

from botocore.exceptions import ClientError


class Archive(Protocol):
    def save_batch(self, data: bytes) -> str: ...
    def save_unreadable(self, data: bytes) -> str: ...


@dataclass(frozen=True)
class ObjectArchive:
    client: Any
    batches: str = "capsule-batches"
    unreadable: str = "capsule-unreadable"
    keep_batches_days: int = 1
    keep_unreadable_days: int = 7

    def prepare(self) -> None:
        create_locked_bucket(self.client, self.batches, self.keep_batches_days)
        _create_bucket(self.client, self.unreadable)
        self.client.put_bucket_lifecycle_configuration(
            Bucket=self.unreadable,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "expire",
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "Expiration": {"Days": self.keep_unreadable_days},
                    }
                ]
            },
        )

    def save_batch(self, data: bytes) -> str:
        return self._save(self.batches, data)

    def save_unreadable(self, data: bytes) -> str:
        return self._save(self.unreadable, data)

    def read_batch(self, batch_hash: str) -> bytes:
        data: bytes = self.client.get_object(Bucket=self.batches, Key=batch_hash)["Body"].read()
        if hashlib.sha256(data).hexdigest() != batch_hash:
            raise ValueError(f"batch {batch_hash} was changed")
        return data

    def _save(self, bucket: str, data: bytes) -> str:
        name = hashlib.sha256(data).hexdigest()
        try:
            self.client.put_object(Bucket=bucket, Key=name, Body=data, IfNoneMatch="*")
        except ClientError as error:
            # The name is the content's hash, so an existing object is the same batch.
            if error.response["Error"]["Code"] != "PreconditionFailed":
                raise
        return name


def create_locked_bucket(client: Any, bucket: str, keep_days: int) -> None:
    """A bucket whose objects nobody can change or delete until they are this old."""
    _create_bucket(client, bucket, ObjectLockEnabledForBucket=True)
    client.put_object_lock_configuration(
        Bucket=bucket,
        ObjectLockConfiguration={
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": keep_days}},
        },
    )


def _create_bucket(client: Any, bucket: str, **options: Any) -> None:
    try:
        client.create_bucket(Bucket=bucket, **options)
    except ClientError as error:
        if error.response["Error"]["Code"] != "BucketAlreadyOwnedByYou":
            raise
