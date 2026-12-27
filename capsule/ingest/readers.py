"""Reading bank events from Kafka and from daily files."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import batched
from typing import Any

from confluent_kafka import Consumer, KafkaError, KafkaException

from capsule.database import Connection
from capsule.ingest.pipeline import Ingester
from capsule.ingest.records import Message, Source


def kafka_consumer(servers: str, group: str = "capsule-ingest", instance: str = "0") -> Any:
    return Consumer(
        {
            "bootstrap.servers": servers,
            "group.id": group,
            # A fixed identity lets a restarted ingester take over from a killed one at once.
            "group.instance.id": f"{group}-{instance}",
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
            "topic.metadata.refresh.interval.ms": 5000,
        }
    )


@dataclass(frozen=True)
class KafkaReader:
    consumer: Any
    ingester: Ingester
    sources: Mapping[str, Source]
    """Sources by topic."""
    batch_size: int = 500

    def run(self, keep_going: Callable[[], bool]) -> None:
        self.consumer.subscribe(list(self.sources))
        try:
            while keep_going():
                self.read_once()
        finally:
            self.consumer.close()

    def read_once(self, timeout: float = 1.0) -> int:
        """Store one batch, then move the Kafka position. A crash in between repeats the batch."""
        by_topic: dict[str, list[Message]] = defaultdict(list)
        polled = self.consumer.consume(self.batch_size, timeout)
        for item in polled:
            if error := item.error():
                if error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
                    continue
                raise KafkaException(error)
            origin = f"kafka:{item.topic()}/{item.partition()}/{item.offset()}"
            by_topic[item.topic()].append(Message(item.value() or b"", origin))
        for topic, messages in by_topic.items():
            self.ingester.ingest(self.sources[topic], messages)
        if by_topic:
            self.consumer.commit(asynchronous=False)
        return sum(map(len, by_topic.values()))


@dataclass(frozen=True)
class FileReader:
    client: Any
    bucket: str
    ingester: Ingester
    sources: Mapping[str, Source]
    """Sources by name. Files are named `<source>/<anything>.jsonl`."""
    batch_size: int = 500

    def read_new(self) -> int:
        """Store every file version not finished before, and return how many there were."""
        count = 0
        for name, version in self._listed():
            source = self.sources.get(name.partition("/")[0])
            if source is None or self._finished(name, version):
                continue
            body = self.client.get_object(Bucket=self.bucket, Key=name, IfMatch=version)["Body"]
            for messages in batched(_messages(name, version, body.iter_lines()), self.batch_size):
                self.ingester.ingest(source, messages)
            self._connection.execute(
                "INSERT INTO ingested_files (name, version) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                [name, version],
            )
            count += 1
        return count

    @property
    def _connection(self) -> Connection:
        return self.ingester.connection

    def _listed(self) -> Iterator[tuple[str, str]]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
            for item in page.get("Contents", []):
                yield item["Key"], item["ETag"]

    def _finished(self, name: str, version: str) -> bool:
        found = self._connection.execute(
            "SELECT 1 FROM ingested_files WHERE name = %s AND version = %s", [name, version]
        ).fetchone()
        return found is not None


def _messages(name: str, version: str, lines: Iterable[bytes]) -> Iterator[Message]:
    for number, line in enumerate(lines, start=1):
        if line.strip():
            yield Message(line, f"file:{name}@{version.strip(chr(34))}#{number}")
