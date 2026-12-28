"""The latest hash of each chain, saved in locked storage outside the database.

A chain alone cannot show that its newest entries were removed, or that an administrator with the
signing key rebuilt all of it. An anchor saved earlier can.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from capsule.canonical import digest
from capsule.database import Connection
from capsule.signing import Signer, Verifier

PURPOSE = "anchor"
CHAINS = {
    "facts": ("fact_links", "link"),
    "ledger": ("ledger", "number"),
}


class AnchorStore(Protocol):
    def save(self, name: str, data: bytes) -> None: ...
    def read_all(self) -> Iterator[tuple[str, bytes]]: ...


@dataclass(frozen=True)
class ObjectAnchors:
    client: Any
    bucket: str = "capsule-anchors"
    keep_days: int = 1

    def prepare(self) -> None:
        from capsule.ingest.archive import create_locked_bucket

        create_locked_bucket(self.client, self.bucket, self.keep_days)

    def save(self, name: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=name, Body=data, IfNoneMatch="*")

    def read_all(self) -> Iterator[tuple[str, bytes]]:
        # Every version is read, because a delete only hides a locked object.
        pages = self.client.get_paginator("list_object_versions")
        for page in pages.paginate(Bucket=self.bucket):
            for version in page.get("Versions", []):
                found = self.client.get_object(
                    Bucket=self.bucket, Key=version["Key"], VersionId=version["VersionId"]
                )
                yield version["Key"], found["Body"].read()


def anchor(connection: Connection, store: AnchorStore, signer: Signer) -> str:
    """Save the latest hash of both chains. Returns the anchor's name."""
    heads = {}
    for chain, (table, number) in CHAINS.items():
        row = connection.execute(
            f"SELECT {number}, hash FROM {table} ORDER BY {number} DESC LIMIT 1".encode()
        ).fetchone()
        heads[chain] = {"number": row[0], "hash": row[1]} if row else None
    now = datetime.now(UTC)
    content = {"store": _identity(connection), "saved_at": now.isoformat(), "heads": heads}
    saved = {
        "content": content,
        "key_id": signer.key_id,
        "signature": signer.sign(PURPOSE, digest(content)).hex(),
    }
    name = f"{content['store']}/{now:%Y%m%dT%H%M%S%fZ}.json"
    store.save(name, json.dumps(saved, sort_keys=True).encode())
    return name


def check_anchors(
    connection: Connection, store: AnchorStore, verifier: Verifier
) -> tuple[int, list[str]]:
    """How many anchors were found, and where the chains no longer match one.

    The signing key decides which anchors belong here. The store's name cannot, because whoever
    can edit this database can also change the name, and every anchor would seem to be missing.
    """
    checked, problems = 0, []
    identity = _identity(connection)
    for name, data in store.read_all():
        saved = json.loads(data)
        content = saved["content"]
        if saved["key_id"] not in verifier.keys and content["store"] != identity:
            continue
        checked += 1
        signature = bytes.fromhex(saved["signature"])
        if not verifier.accepts(saved["key_id"], PURPOSE, digest(content), signature):
            problems.append(f"anchor {name}: the signature is not valid")
            continue
        if content["store"] != identity:
            problems.append(f"anchor {name}: was saved for another store with the same key")
        for chain, head in content["heads"].items():
            if head is None:
                continue
            table, number = CHAINS[chain]
            row = connection.execute(
                f"SELECT hash FROM {table} WHERE {number} = %s".encode(), [head["number"]]
            ).fetchone()
            if row is None:
                problems.append(f"{chain}: entry {head['number']} was removed (anchor {name})")
            elif row[0] != head["hash"]:
                problems.append(f"{chain}: history before {name} was rewritten")
    return checked, problems


def _identity(connection: Connection) -> str:
    row = connection.execute("SELECT id FROM store_identity").fetchone()
    assert row is not None
    return str(row[0])
