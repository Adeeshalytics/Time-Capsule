import json
import os
import signal
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID, uuid4

import psycopg
import typer

from capsule.database import allow_login, app_url, database_url, migrate, up_to_date
from capsule.definitions import Context, Lock, Verdict, compare, load
from capsule.features import refresh, register
from capsule.generate import stale, write
from capsule.history import verify_facts
from capsule.settings import (
    Keys,
    MissingKeys,
    anchor_days,
    archive_days,
    context_file,
    embedder,
    generated_folder,
    kafka_servers,
    key_file,
    lineage_url,
    notice_hosts,
    object_client,
)
from capsule.tracing import start_exporting

if TYPE_CHECKING:
    from capsule.agents.run import FraudAgent, Progress
    from capsule.auditor import Records, Writer
    from capsule.ingest.pipeline import Ingester

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False)
ingest = typer.Typer(no_args_is_help=True, help="Store bank records.")
app.add_typer(ingest, name="ingest")
quarantine = typer.Typer(no_args_is_help=True, help="Review held records.")
app.add_typer(quarantine, name="quarantine")

agent = typer.Typer(no_args_is_help=True, help="Run the fraud agent.")
app.add_typer(agent, name="agent")
review = typer.Typer(no_args_is_help=True, help="Decide what a replay would change.")
app.add_typer(review, name="review")
policies = typer.Typer(no_args_is_help=True, help="Keep policy documents and who may read them.")
app.add_typer(policies, name="policies")
auditor = typer.Typer(no_args_is_help=True, help="Ask why a decision was made.")
app.add_typer(auditor, name="auditor")
notices = typer.Typer(no_args_is_help=True, help="Recall notices that could not be delivered.")
app.add_typer(notices, name="notices")

Person = Annotated[str, typer.Option(help="Who decided")]
Note = Annotated[str, typer.Option(help="Why")]


@app.callback()
def main() -> None:
    """Prove what an AI agent knew when it made a decision."""
    from capsule.privacy.masking import mask_logs

    # Logging must be safe even when the context file cannot be read.
    try:
        mask_logs(load(context_file()).personal_data)
    except (OSError, ValueError):
        mask_logs(())


@app.command()
def init() -> None:
    """Create the keys, tables and buckets. Safe to run again."""
    from capsule.ingest.archive import ObjectArchive
    from capsule.verify import ObjectAnchors

    created = Keys.create()
    typer.echo(f"Keys      {'created in ' + str(key_file()) if created else 'kept'}")
    with psycopg.connect(database_url(), autocommit=True) as connection:
        typer.echo(f"Tables    {len(migrate(connection))} migrations applied")
        if login := os.environ.get("CAPSULE_APP_DATABASE_URL"):
            allow_login(connection, login)
            typer.echo("Login     ready for the application")
    ObjectArchive(object_client(), keep_batches_days=archive_days()).prepare()
    ObjectAnchors(object_client(), keep_days=anchor_days()).prepare()
    typer.echo("Archive   ready")


@app.command()
def wait(
    seconds: Annotated[int, typer.Option(help="How long to wait before giving up")] = 300,
    api: Annotated[bool, typer.Option("--api", help="Also wait for the API")] = False,
) -> None:
    """Wait until the tables for this version exist."""
    import httpx

    stop, address = _stop_on_signal(), os.environ.get("CAPSULE_API", API)
    for _ in range(seconds):
        try:
            with psycopg.connect(app_url(), autocommit=True, connect_timeout=5) as connection:
                ready = up_to_date(connection)
            if ready and (not api or httpx.get(f"{address}/readyz").is_success):
                return
        except (psycopg.Error, httpx.HTTPError):
            pass
        if stop.wait(1):
            break
    typer.echo("Not ready in time", err=True)
    raise typer.Exit(1)


@app.command()
def features(
    every: Annotated[
        int, typer.Option(help="Seconds between refreshes. 0 refreshes once and stops.")
    ] = 0,
    feast: Annotated[bool, typer.Option(help="Also load the values into Feast")] = False,
) -> None:
    """Calculate features from new facts."""
    from capsule.lineage import Lineage

    stop, context = _stop_on_signal(), _context()
    lineage = Lineage.to(lineage_url())
    with psycopg.connect(app_url(), autocommit=True) as connection:
        online = None
        if feast:
            from capsule.features.feast import SCHEMA, FeastValues

            with psycopg.connect(database_url(), autocommit=True) as owner:
                owner.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}".encode())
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


Api = Annotated[str, typer.Option(envvar="CAPSULE_API", help="Address of the Context API")]
ModelName = Annotated[
    str, typer.Option(envvar="CAPSULE_MODEL", help="`rules`, or a chat model like ollama:qwen3:4b")
]
API = "http://127.0.0.1:8000"


@agent.command("run")
def run_agent(
    alerts: Annotated[str, typer.Argument(help="A file or address with the bank's alerts")],
    case: Annotated[str, typer.Option(help="Decide only this case")] = "",
    api: Api = API,
    model: ModelName = "rules",
) -> None:
    """Decide alerts. A proposed block waits for a person."""
    from capsule.agents.client import ApiError
    from capsule.agents.run import read_alerts

    chosen = [a for a in read_alerts(_read_alerts(alerts)) if case in ("", a.case_id)]
    if not chosen:
        typer.echo("No such alert", err=True)
        raise typer.Exit(1)
    with _agent(api, model) as fraud:
        for alert in chosen:
            try:
                _show_progress(fraud.run(alert))
            except ApiError as error:
                typer.echo(f"{alert.case_id} stopped: {error}", err=True)
                typer.echo("Run the command again to carry on from here", err=True)
                raise typer.Exit(1) from error


@agent.command("waiting")
def waiting_blocks(api: Api = API, model: ModelName = "rules") -> None:
    """Show proposed blocks that wait for a person."""
    with _agent(api, model) as fraud:
        found = fraud.waiting()
    for progress in found:
        _show_progress(progress)
    if not found:
        typer.echo("Nothing is waiting")


@agent.command("answer")
def answer_block(
    case_id: str,
    approve: Annotated[bool, typer.Option("--approve/--refuse")],
    by: Person,
    api: Api = API,
    model: ModelName = "rules",
) -> None:
    """Approve or refuse a proposed block. A refused one is escalated."""
    from capsule.agents.run import NotWaiting

    with _agent(api, model) as fraud:
        try:
            _show_progress(fraud.answer(case_id, approved=approve, by=by))
        except NotWaiting as error:
            typer.echo(f"{case_id} is not waiting for an answer", err=True)
            raise typer.Exit(1) from error


@app.command()
def demo(
    api: Api = API,
    model: ModelName = "rules",
    samples: Annotated[Path, typer.Option()] = Path("samples"),
) -> None:
    """Play the whole story on synthetic data. Needs an empty store and a running API."""
    from capsule.agents.model import open_model
    from capsule.ingest.archive import ObjectArchive
    from capsule.walkthrough import NotEmpty, Walkthrough

    keys = _keys()
    load_policies()
    with psycopg.connect(app_url(), autocommit=True) as connection:
        story = Walkthrough(
            connection,
            database_url(),
            _context(),
            keys.signer,
            keys.vault,
            ObjectArchive(object_client()),
            open_model(model),
            lambda: _agent(api, model),
            typer.echo,
            samples,
            embedder(),
        )
        try:
            story.run()
        except NotEmpty as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error
    save_anchor()
    typer.echo("\nNow resolve a case yourself. Open the review screen, signed in for an hour:")
    open_screen(api=os.environ.get("CAPSULE_PUBLIC_API", api), show=False)


@app.command()
def explain(case: Annotated[str, typer.Argument(help="A case or decision ID")]) -> None:
    """Show what the agent was given, what was known, and what was true."""
    from capsule.explain import NoSuchDecision, as_text, latest_decision
    from capsule.explain import explain as explain_decision

    keys = _keys()
    with psycopg.connect(app_url(), autocommit=True) as connection:
        try:
            try:
                decision_id = UUID(case)
            except ValueError:
                decision_id = latest_decision(connection, case)
            found = explain_decision(connection, decision_id, keys.signer.verifier)
        except NoSuchDecision as error:
            typer.echo(f"No decision for {case}", err=True)
            raise typer.Exit(1) from error
    typer.echo(as_text(found))


@app.command()
def impact(
    change: Annotated[str, typer.Argument(help="A batch, ingestion run or fact ID")] = "",
    policy: Annotated[str, typer.Option(help="A policy document with a late version")] = "",
) -> None:
    """Find every past decision that new or corrected data affects."""
    from capsule.impact import UnknownChange, of_facts, of_policy, positions_of

    if bool(change) == bool(policy):
        typer.echo("Give either a change or --policy", err=True)
        raise typer.Exit(2)

    with psycopg.connect(app_url(), autocommit=True) as connection:
        try:
            found = (
                of_policy(connection, policy)
                if policy
                else of_facts(connection, positions_of(connection, change))
            )
        except UnknownChange as error:
            typer.echo(f"No facts from {change}", err=True)
            raise typer.Exit(1) from error
    for effect in found.effects:
        typer.echo(
            f"{effect.case_id}  {effect.feature:<15} {effect.before or 'unknown':>10} ->"
            f" {effect.after or 'unknown':<10} {effect.cause}"
        )
    typer.echo(f"{found.considered} decisions could be affected")
    typer.echo(f"{len(found.decisions)} have a value that changes")
    typer.echo(f"Impact run {found.run_id}")


@app.command()
def replay(
    run: Annotated[UUID, typer.Argument(help="An impact run")], model: ModelName = "rules"
) -> None:
    """Run affected decisions again, and send those that change to a person."""
    from capsule.agents.model import open_model
    from capsule.replay import NoSuchRun, replay_impact

    verifier = _keys().signer.verifier
    with psycopg.connect(app_url(), autocommit=True) as connection:
        rows = connection.execute("SELECT id, case_id FROM decisions")
        cases: dict[UUID, str] = {row[0]: row[1] for row in rows}
        try:
            done = replay_impact(
                connection,
                run,
                open_model(model),
                verifier,
                lambda one: typer.echo(f"{cases[one.decision_id]}  {one.result:<13} {one.detail}"),
                embedder(),
            )
        except NoSuchRun as error:
            typer.echo(f"No impact run {run}", err=True)
            raise typer.Exit(1) from error
    for result, meaning in [
        ("same", "same decision"),
        ("changed", "would change, sent to review"),
        ("inconclusive", "inconclusive"),
    ]:
        typer.echo(f"{sum(one.result == result for one in done):>5}  {meaning}")


@app.command()
def worker(
    every: Annotated[float, typer.Option(help="Seconds to wait when there is no work")] = 1.0,
    model: ModelName = "rules",
) -> None:
    """Do the impact searches and replays asked for through the API, and send recall notices."""
    import httpx

    from capsule.agents.model import open_model
    from capsule.notices import Courier, NoticeKey
    from capsule.work import Worker, handlers

    stop, signer = _stop_on_signal(), _keys().signer
    jobs = Worker(app_url(), handlers(lambda: open_model(model), signer.verifier, embedder()))
    key = NoticeKey.from_secret(signer.key.private_bytes_raw())
    with httpx.Client(timeout=10, follow_redirects=False) as http:
        courier = Courier(app_url(), key, http, notice_hosts())
        while not stop.is_set():
            # Both get a turn, so a long queue of one never holds up the other.
            worked, sent = jobs.do_one(), courier.send_one()
            if not worked and not sent:
                stop.wait(every)


@notices.command("dead")
def show_dead_notices() -> None:
    """Show notices that were given up on."""
    from capsule.notices import dead_notices

    with psycopg.connect(app_url(), autocommit=True) as connection:
        found = dead_notices(connection)
    for notice in found:
        typer.echo(f"{notice.id}  {notice.url}  {notice.last_error} after {notice.attempts} tries")
    if not found:
        typer.echo("Every notice was delivered or is still being tried")


@notices.command("resend")
def resend_notices(
    notice: Annotated[UUID | None, typer.Argument(help="Leave out for all of them")] = None,
) -> None:
    """Try dead notices again."""
    from capsule.notices import resend

    with psycopg.connect(app_url(), autocommit=True) as connection:
        typer.echo(f"{resend(connection, notice)} notices will be tried again")


@auditor.command("ask")
def ask_auditor(question: str, api: Api = API, model: ModelName = "rules") -> None:
    """Ask about one case, such as: why was case 1001 cleared?"""
    import asyncio

    from capsule.agents.client import ApiError
    from capsule.auditor import ask

    try:
        answer = asyncio.run(ask(question, _records(api), _writer(model)))
    except ApiError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(answer.text)


@auditor.command("serve")
def serve_auditor(
    host: str = "127.0.0.1",
    port: int = 8001,
    url: Annotated[str, typer.Option(help="The address other agents use")] = "",
    api: Api = API,
    model: ModelName = "rules",
) -> None:
    """Let other agents ask questions over A2A."""
    import uvicorn

    from capsule.api.main import limiter_from_environment, tokens_from_environment
    from capsule.auditor.server import Auditor, create_auditor

    start_exporting("auditor")
    served = create_auditor(
        url or f"http://{host}:{port}/",
        Auditor(api, _writer(model)),
        tokens_from_environment(_keys()),
        limiter_from_environment(),
    )
    uvicorn.run(served, host=host, port=port, log_config=None)


@auditor.command("tools")
def serve_tools(api: Api = API) -> None:
    """Serve the read-only MCP tools over standard input and output."""
    from capsule.auditor import tool_server

    tool_server(_records(api)).run()


@policies.command("load")
def load_policies(folder: Annotated[Path, typer.Argument()] = Path("policies")) -> None:
    """Store new policy versions, and make access match the context file."""
    from capsule.policies import ChangedVersion, add_version, apply_access, read_policy

    with psycopg.connect(app_url(), autocommit=True) as connection:
        try:
            files = sorted(folder.glob("*.md"))
            added = sum(add_version(connection, read_policy(f), embedder()) for f in files)
        except (ChangedVersion, ValueError) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error
        changed = apply_access(connection, _context())
    typer.echo(f"{added} versions stored, {changed} access rules changed")


@policies.command("revoke")
def revoke_policy(caller: str, document: str) -> None:
    """Stop a caller reading a document, from the next search on.

    Remove it from the context file too, or the next load gives it back.
    """
    from capsule.policies import set_access

    with psycopg.connect(app_url(), autocommit=True) as connection:
        done = set_access(connection, caller, document, allowed=False)
    typer.echo("Access removed" if done else "There was no access to remove")


@review.command("open")
def open_screen(
    api: Api = API,
    caller: str = "reviewer",
    show: Annotated[bool, typer.Option(help="Open the browser")] = True,
) -> None:
    """Open the review screen, signed in for an hour."""
    from capsule.api.main import local_tokens

    scopes = ["receipts:read", "reviews:write"]
    issued = local_tokens(_keys()).issue(caller, scopes, timedelta(hours=1))
    # Browsers never send the part after `#`, so the token stays out of server logs.
    address = f"{api}/review/#token={issued}"
    if show:
        typer.launch(address)
        typer.echo("Opened the review screen in your browser")
    else:
        typer.echo(address)


@review.command("list")
def list_reviews() -> None:
    """Show decisions that wait for a person."""
    from capsule.replay import open_reviews

    with psycopg.connect(app_url(), autocommit=True) as connection:
        found = open_reviews(connection)
    for one in found:
        typer.echo(f"{one.id}  {one.case_id}  {one.detail}")
    if not found:
        typer.echo("Nothing to review")


@review.command("resolve")
def resolve_review(
    review_id: UUID,
    accept: Annotated[
        bool, typer.Option("--accept/--reopen", help="Keep the decision, or reopen the case")
    ],
    by: Person,
    note: Note,
) -> None:
    """Record what a person decided. The original decision stays as it was."""
    from capsule.replay import AlreadyResolved, NoSuchReview, resolve

    signer = _keys().signer
    with psycopg.connect(app_url(), autocommit=True) as connection:
        try:
            resolution: Literal["accepted", "reopened"] = "accepted" if accept else "reopened"
            resolve(connection, signer, review_id, resolution, by=by, reason=note)
        except NoSuchReview as error:
            typer.echo("No such review", err=True)
            raise typer.Exit(1) from error
        except AlreadyResolved as error:
            typer.echo("This review was already resolved", err=True)
            raise typer.Exit(1) from error
    typer.echo(f"Recorded: {resolution}")


@app.command()
def erase(
    customer: str,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask first")] = False,
) -> None:
    """Destroy a customer's key, so their personal data can never be read again."""
    keys = _keys()
    with psycopg.connect(app_url(), autocommit=True) as connection:
        known = connection.execute(
            "SELECT 1 FROM facts WHERE customer_id = %(id)s"
            " UNION ALL SELECT 1 FROM customer_keys WHERE customer_id = %(id)s LIMIT 1",
            {"id": customer},
        ).fetchone()
        if not known:
            typer.echo("No such customer, so nothing was erased", err=True)
            raise typer.Exit(1)
        if not yes:
            typer.confirm(f"Erase the personal data of {customer} for good?", abort=True)
        done = keys.vault.erase(connection, customer)
    typer.echo("Erased. Receipts still verify" if done else "Already erased")


@app.command()
def verify(
    anchors: Annotated[bool, typer.Option(help="Also compare with the locked anchors")] = True,
) -> None:
    """Find any changed fact, receipt or decision, and any value that cannot be explained."""
    from capsule.verify import ObjectAnchors, check_anchors, verify_ledger

    verifier, checked = _keys().signer.verifier, 0
    with psycopg.connect(app_url(), autocommit=True) as connection:
        problems = verify_facts(connection, verifier) + verify_ledger(connection, verifier)
        if anchors:
            checked, found = check_anchors(connection, ObjectAnchors(object_client()), verifier)
            problems += found
        connection.execute("INSERT INTO verifications (problems) VALUES (%s)", [len(problems)])
    for problem in problems:
        typer.echo(problem, err=True)
    if problems:
        typer.echo(f"{len(problems)} problems found", err=True)
        raise typer.Exit(1)
    typer.echo("Facts, receipts and decisions are intact, and every value was rebuilt")
    if anchors:
        typer.echo(
            f"Matched {checked} anchors" if checked else "No anchors yet: run capsule anchor"
        )


@app.command()
def metrics(port: Annotated[int, typer.Option()] = 9100) -> None:
    """Serve numbers about the store to Prometheus."""
    from capsule.metrics import serve_store_metrics

    serve_store_metrics(app_url(), port, _stop_on_signal())


@app.command("anchor")
def save_anchor(
    every: Annotated[int, typer.Option(help="Seconds between anchors. 0 saves one.")] = 0,
) -> None:
    """Save the latest hashes in locked storage, so later rewriting can be found."""
    from capsule.verify import ObjectAnchors, anchor

    stop, signer, store = _stop_on_signal(), _keys().signer, ObjectAnchors(object_client())
    with psycopg.connect(app_url(), autocommit=True) as connection:
        while True:
            typer.echo(f"Saved {anchor(connection, store, signer)}")
            if not every or stop.wait(every):
                break


@ingest.command()
def files(bucket: Annotated[str, typer.Option()] = "bank-drops") -> None:
    """Store every new daily file, then stop."""
    from capsule.ingest.readers import FileReader

    with psycopg.connect(app_url(), autocommit=True) as connection:
        reader = FileReader(
            object_client(),
            bucket,
            _ingester(connection),
            {s.name: s for s in _context().ingest_sources()},
        )
        typer.echo(f"{reader.read_new()} new files stored")


@ingest.command()
def samples(
    phase: Annotated[Literal["before", "after"], typer.Argument(help="First data, or late data")],
    folder: Annotated[Path, typer.Option()] = Path("samples"),
) -> None:
    """Store the sample bank data, moved to the present."""
    from capsule.demo import NotLoaded, load_phase

    with psycopg.connect(app_url(), autocommit=True) as connection:
        sources = _context().ingest_sources()
        try:
            ingester = _ingester(connection)
            added = load_phase(connection, ingester, sources, folder, phase)
        except NotLoaded as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error
    typer.echo(f"{added} facts added by run {ingester.run_id}")


@ingest.command()
def stream() -> None:
    """Store events from Kafka until stopped."""
    from capsule.ingest.readers import KafkaReader, kafka_consumer

    stop = _stop_on_signal()
    with psycopg.connect(app_url(), autocommit=True) as connection:
        reader = KafkaReader(
            kafka_consumer(kafka_servers()),
            _ingester(connection),
            {s.topic: s for s in _context().ingest_sources()},
        )
        reader.run(lambda: not stop.is_set())


@quarantine.command("list")
def list_held(limit: Annotated[int, typer.Option()] = 50) -> None:
    """Show the oldest held records."""
    with psycopg.connect(app_url(), autocommit=True) as connection:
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
    from capsule.quality.quarantine import release

    keys = _keys()
    with psycopg.connect(app_url(), autocommit=True) as connection:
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
    from capsule.quality.quarantine import reject

    with psycopg.connect(app_url(), autocommit=True) as connection:
        _decide(lambda: reject(connection, held_id, by=by, note=note))
    typer.echo("Rejected")


def _decide[T](action: Callable[[], T]) -> T:
    from capsule.quality.quarantine import CannotRelease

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


def _records(api: str) -> "Records":
    from capsule.agents.run import client_token
    from capsule.api.main import local_tokens
    from capsule.auditor import Records

    token = client_token(os.environ.get("CAPSULE_TOKEN")) or local_tokens(_keys()).issue(
        "auditor", ["receipts:read"], timedelta(hours=1)
    )
    return Records(api, token)


def _writer(model: str) -> "Writer":
    from capsule.auditor import ChatWriter, PlainWriter

    return PlainWriter() if model == "rules" else ChatWriter(model)


def _agent(api: str, model: str) -> AbstractContextManager["FraudAgent"]:
    from capsule.agents.fraud import CALLER
    from capsule.agents.model import open_model
    from capsule.agents.run import client_token, open_agent
    from capsule.api.main import local_tokens

    start_exporting("fraud-agent")
    token = client_token(os.environ.get("CAPSULE_TOKEN")) or local_tokens(_keys()).issue(
        CALLER, ["context:read", "decisions:write"], timedelta(hours=1)
    )
    return open_agent(database_url(), api, token, open_model(model))


def _show_progress(progress: "Progress") -> None:
    state = progress.outcome if progress.decision_id else "waiting for approval to block"
    typer.echo(f"{progress.case_id}  {state:<10} {progress.reason}")


def _read_alerts(place: str) -> list[dict[str, Any]]:
    if place.startswith(("http://", "https://")):
        import httpx

        data = httpx.get(place, timeout=30).raise_for_status().json()
    else:
        data = json.loads(Path(place).read_text("utf-8"))
    alerts: list[dict[str, Any]] = data["alerts"] if isinstance(data, dict) else data
    return alerts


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


def _ingester(connection: psycopg.Connection) -> "Ingester":
    from capsule.ingest.archive import ObjectArchive
    from capsule.ingest.pipeline import Ingester
    from capsule.lineage import Lineage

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
