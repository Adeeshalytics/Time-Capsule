import signal
import threading
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import psycopg
import typer

from capsule.database import database_url, migrate
from capsule.definitions import Context, Lock, Verdict, compare, load
from capsule.features import refresh, register
from capsule.generate import stale, write
from capsule.history import verify_facts
from capsule.ingest.archive import ObjectArchive
from capsule.ingest.pipeline import Ingester
from capsule.ingest.readers import FileReader, KafkaReader, kafka_consumer
from capsule.lineage import Lineage
from capsule.quality.quarantine import CannotRelease, reject, release
from capsule.settings import (
    Keys,
    MissingKeys,
    context_file,
    generated_folder,
    kafka_servers,
    key_file,
    lineage_url,
    object_client,
)

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False)
ingest = typer.Typer(no_args_is_help=True, help="Store bank records.")
app.add_typer(ingest, name="ingest")
quarantine = typer.Typer(no_args_is_help=True, help="Review held records.")
app.add_typer(quarantine, name="quarantine")

type Person = Annotated[str, typer.Option(help="Who decided")]
type Note = Annotated[str, typer.Option(help="Why")]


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
def features(
    every: Annotated[
        int, typer.Option(help="Seconds between refreshes. 0 refreshes once and stops.")
    ] = 0,
    feast: Annotated[bool, typer.Option(help="Also load the values into Feast")] = False,
) -> None:
    """Calculate features from new facts."""
    stop, context = _stop_on_signal(), _context()
    lineage = Lineage.to(lineage_url())
    with psycopg.connect(database_url(), autocommit=True) as connection:
        online = None
        if feast:
            from capsule.features.feast import SCHEMA, FeastValues

            connection.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}".encode())
            online = FeastValues.open(database_url(), context, generated_folder())
        while True:
            values = refresh(connection, context)
            if values:
                sources = sorted({f"facts/{f.source}" for f in context.features.values()})
                names = [f"feature/{name}" for name in sorted(context.features)]
                lineage.record("features", sources, names)
            loaded = online.load_new(connection, register(connection, context)) if online else 0
            if values or loaded or not every:
                typer.echo(f"{len(values)} values calculated, {loaded} loaded into Feast")
            if not every or stop.wait(every):
                break


@app.command()
def serve(
    host: Annotated[str, typer.Option()] = "127.0.0.1", port: Annotated[int, typer.Option()] = 8000
) -> None:
    """Run the Context API."""
    import uvicorn

    _keys()
    uvicorn.run(
        "capsule.api.main:app_from_environment", factory=True, host=host, port=port, workers=1
    )


@app.command()
def token(
    caller: str,
    scope: Annotated[list[str], typer.Option(help="Repeat for each scope")],
    minutes: Annotated[int, typer.Option(min=1, max=720)] = 60,
) -> None:
    """Issue a local access token, for running without Keycloak."""
    from capsule.api.auth import SCOPES
    from capsule.api.main import local_tokens

    if unknown := set(scope) - set(SCOPES):
        typer.echo(f"Unknown scope {', '.join(unknown)}. Use {', '.join(SCOPES)}", err=True)
        raise typer.Exit(2)
    typer.echo(local_tokens(_keys()).issue(caller, scope, timedelta(minutes=minutes)))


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
            object_client(),
            bucket,
            _ingester(connection),
            {s.name: s for s in _context().ingest_sources()},
        )
        typer.echo(f"{reader.read_new()} new files stored")


@ingest.command()
def stream() -> None:
    """Store events from Kafka until stopped."""
    stop = _stop_on_signal()
    with psycopg.connect(database_url(), autocommit=True) as connection:
        reader = KafkaReader(
            kafka_consumer(kafka_servers()),
            _ingester(connection),
            {s.topic: s for s in _context().ingest_sources()},
        )
        reader.run(lambda: not stop.is_set())


@quarantine.command("list")
def list_held(limit: Annotated[int, typer.Option()] = 50) -> None:
    """Show the oldest held records."""
    with psycopg.connect(database_url(), autocommit=True) as connection:
        rows = connection.execute(
            "SELECT id, source, held_at, failed, detail FROM quarantine WHERE status = 'held'"
            " ORDER BY held_at, id LIMIT %s",
            [limit],
        ).fetchall()
    for held_id, source, held_at, failed, detail in rows:
        typer.echo(f"{held_id:>6}  {held_at:%Y-%m-%d %H:%M}  {source:<13} {failed:<16} {detail}")
    if not rows:
        typer.echo("Nothing is held")


@quarantine.command("release")
def release_held(held_id: int, by: Person, note: Note) -> None:
    """Add a held record to the history, learned now."""
    keys = _keys()
    with psycopg.connect(database_url(), autocommit=True) as connection:
        fact_id = _decide(
            lambda: release(
                connection,
                held_id,
                sources={s.name: s for s in _context().ingest_sources()},
                by=by,
                note=note,
                run_id=uuid4(),
                signer=keys.signer,
            )
        )
    typer.echo(f"Released as fact {fact_id}")


@quarantine.command("reject")
def reject_held(held_id: int, by: Person, note: Note) -> None:
    """Keep a held record out of the history for good."""
    with psycopg.connect(database_url(), autocommit=True) as connection:
        _decide(lambda: reject(connection, held_id, by=by, note=note))
    typer.echo("Rejected")


def _decide[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except KeyError as error:
        typer.echo(f"No held record {error}", err=True)
    except CannotRelease as error:
        typer.echo(f"Not possible: {error}", err=True)
    raise typer.Exit(1)


@app.command()
def build(
    check: Annotated[
        bool, typer.Option("--check", help="Change nothing; fail if a file is out of date")
    ] = False,
) -> None:
    """Generate SQL, Feast definitions, clients and tool descriptions from the context file."""
    context, folder = _context(), generated_folder()
    if not check:
        write(context, folder)
        typer.echo(f"{context.name} {context.version} written to {folder}")
        return
    different = stale(context, folder)
    for name in different:
        typer.echo(f"out of date: {folder / name}", err=True)
    if different:
        raise typer.Exit(1)
    typer.echo("Generated files are up to date")


@app.command()
def diff(old_lock: Path) -> None:
    """Compare the context file with an earlier lock file. Fails on a breaking change."""
    old = Lock.read(old_lock)
    if old is None:
        typer.echo(f"{old_lock} does not exist", err=True)
        raise typer.Exit(2)
    changes = compare(old.context, _context())
    for change in changes:
        typer.echo(str(change))
    if not changes:
        typer.echo("No changes")
    if any(change.verdict is Verdict.BREAKING for change in changes):
        raise typer.Exit(1)


def _stop_on_signal() -> threading.Event:
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    return stop


def _context() -> Context:
    try:
        return load(context_file())
    except (OSError, ValueError) as error:
        typer.echo(f"{context_file()}: {error}", err=True)
        raise typer.Exit(2) from error


def _ingester(connection: psycopg.Connection) -> Ingester:
    keys = _keys()
    return Ingester(
        connection,
        ObjectArchive(object_client()),
        keys.vault,
        keys.signer,
        run_id=uuid4(),
        lineage=Lineage.to(lineage_url()),
    )


def _keys() -> Keys:
    try:
        return Keys.load()
    except MissingKeys as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
