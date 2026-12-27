import json
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import batched
from typing import Any
from uuid import uuid4

from capsule.database import Connection
from capsule.definitions import load
from capsule.ingest.pipeline import Ingester
from capsule.ingest.records import Message
from capsule.privacy import Vault
from capsule.signing import Signer
from tests.ingest.helpers import ROOT, SOURCES, MemoryArchive

CONTEXT = load(ROOT / "contexts" / "fraud.yaml")
SAMPLES = ROOT / "samples"
ANSWERS = json.loads((SAMPLES / "answers.json").read_text("utf-8"))
AS_OF = datetime.fromisoformat(ANSWERS["asOf"])


def ingest_sample(connection: Connection, signer: Signer, phase: str) -> None:
    ingester = Ingester(connection, MemoryArchive(), _VAULT, signer, uuid4())
    for source in SOURCES:
        path = SAMPLES / phase / f"{source.name}.jsonl"
        if path.exists():
            for messages in batched(_lines(phase, path.name), 1000):
                ingester.ingest(source, messages)


def _lines(phase: str, name: str) -> Iterator[Message]:
    for number, line in enumerate((SAMPLES / phase / name).read_bytes().splitlines()):
        yield Message(line, f"{phase}/{name}#{number}")


_VAULT = Vault(Vault.new_master_key())


def expected_values(*phases: str) -> dict[str, dict[str, str | None]]:
    """Every customer's features, worked out from the sample files without the store's SQL."""
    bad = {item["key"] for item in ANSWERS["answers"]["bad"]}
    latest: dict[str, dict[str, Any]] = {}
    for phase in phases:
        for name, key in [("transactions", "transaction_id"), ("devices", "device_event_id")]:
            for line in (SAMPLES / phase / f"{name}.jsonl").read_text("utf-8").splitlines():
                if line == '{"broken":' or "owner_full_name" in line:
                    continue
                record = json.loads(line)
                old = latest.get(record[key])
                if record[key] not in bad and (
                    old is None or old["revision"] <= record["revision"]
                ):
                    latest[record[key]] = record

    payments, devices = defaultdict(list), defaultdict(list)
    for record in latest.values():
        if record.get("withdrawn"):
            continue
        if "device_id" in record:
            devices[record["customer_id"]].append(record)
        else:
            payments[record["customer_id"]].append(record)

    values: dict[str, dict[str, str | None]] = {}
    for customer, seen in devices.items():
        first: dict[str, datetime] = {}
        for record in seen:
            when = datetime.fromisoformat(record["seen_at"])
            first[record["device_id"]] = min(when, first.get(record["device_id"], when))
        aged = [
            (AS_OF - datetime.fromisoformat(record["occurred_at"]), record)
            for record in payments[customer]
        ]
        amounts = [Decimal(r["amount_lkr"]) for age, r in aged if age < timedelta(days=30)]
        average = (sum(amounts, Decimal(0)) / len(amounts)).quantize(Decimal("0.01"), ROUND_HALF_UP)
        values[customer] = {
            "txn_count_24h": str(sum(age < timedelta(days=1) for age, _ in aged)),
            "avg_amount_30d": str(average),
            "countries_7d": str(len({r["country"] for age, r in aged if age < timedelta(days=7)})),
            "new_device": str(
                any(AS_OF - moment < timedelta(days=1) for moment in first.values())
            ).lower(),
        }
    return values
