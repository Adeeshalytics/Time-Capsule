import signal
import threading
from typing import Annotated
from uuid import uuid4

import psycopg
import typer

from capsule.database import database_url, migrate
from capsule.history import verify_facts
from capsule.ingest.archive import ObjectArchive
from capsule.ingest.bank import SOURCES
from capsule.ingest.pipeline import Ingester
from capsule.ingest.readers import FileReader, KafkaReader, kafka_consumer
from capsule.settings import Keys, MissingKeys, kafka_servers, key_file, object_client

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False)
ingest = typer.Typer(no_args_is_help=True, help="Store bank records.")
app.add_typer(ingest, name="ingest")


@app.callback()
def main() -> None:
    """Prove what an AI agent knew when it made a decision."""


@app.command()
def init() -> None:
    """Create the keys, tables and buckets. Safe to run again."""
    created = Keys.create()
    typer.echo(f"Keys      {'created' if created else 'kept'} in {key_file()}")
    with psycopg.connect(database_url(), autocommit=True) as connection:
        typer.echo(f"Tables    {len(migrate(connection))} migrations applied")
    ObjectArchive(object_client()).prepare()
    typer.echo("Archive   ready")


@app.command()
def verify() -> None:
    """Check that no stored fact was changed, removed or added outside the store."""
    keys = _keys()
    with psycopg.connect(database_url(), autocommit=True) as connection:
        problems = verify_facts(connection, keys.signer.verifier)
    for problem in problems:
        typer.echo(problem, err=True)
    if problems:
        raise typer.Exit(1)
    typer.echo("Fact history is intact")


@ingest.command()
def files(bucket: Annotated[str, typer.Option()] = "bank-drops") -> None:
    """Store every new daily file, then stop."""
    with psycopg.connect(database_url(), autocommit=True) as connection:
        reader = FileReader(
            object_client(), bucket, _ingester(connection), {s.name: s for s in SOURCES}
        )
        typer.echo(f"{reader.read_new()} new files stored")


@ingest.command()
def stream() -> None:
    """Store events from Kafka until stopped."""
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    with psycopg.connect(database_url(), autocommit=True) as connection:
        reader = KafkaReader(
            kafka_consumer(kafka_servers()), _ingester(connection), {s.topic: s for s in SOURCES}
        )
        reader.run(lambda: not stop.is_set())


def _ingester(connection: psycopg.Connection) -> Ingester:
    keys = _keys()
    return Ingester(
        connection, ObjectArchive(object_client()), keys.vault, keys.signer, run_id=uuid4()
    )


def _keys() -> Keys:
    try:
        return Keys.load()
    except MissingKeys as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
