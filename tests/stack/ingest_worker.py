"""A real ingester in its own process, so a test can kill it."""

import base64
import sys
from uuid import uuid4

import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from capsule.ingest.pipeline import Ingester
from capsule.ingest.readers import KafkaReader, kafka_consumer
from capsule.ingest.records import Source
from capsule.privacy import Vault
from capsule.settings import kafka_servers
from capsule.signing import Signer
from tests.ingest.helpers import MemoryArchive


def main(url: str, topic: str, master_key: str, signing_key: str) -> None:
    source = Source(
        name="payments",
        topic=topic,
        key="payment_id",
        event_time="paid_at",
        columns=frozenset({"amount", "payer"}),
        personal=frozenset({"payer"}),
    )
    signer = Signer(Ed25519PrivateKey.from_private_bytes(base64.b64decode(signing_key)))
    with psycopg.connect(url, autocommit=True) as connection:
        ingester = Ingester(
            connection, MemoryArchive(), Vault(base64.b64decode(master_key)), signer, uuid4()
        )
        consumer = kafka_consumer(kafka_servers(), group=topic)
        reader = KafkaReader(consumer, ingester, {topic: source}, batch_size=40)
        reader.run(lambda: True)


if __name__ == "__main__":
    main(*sys.argv[1:])
