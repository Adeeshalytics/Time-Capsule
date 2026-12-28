"""The whole story on synthetic data: decide, correct, explain, replay, and catch tampering."""

import json
import time
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from capsule.agents.model import Model
from capsule.agents.run import FraudAgent, read_alerts
from capsule.database import Connection
from capsule.definitions import Context
from capsule.demo import load_phase
from capsule.explain import as_text, explain, latest_decision
from capsule.features import refresh
from capsule.impact import Impact, of_facts, positions_of
from capsule.ingest.pipeline import Ingester
from capsule.policies import Embedder
from capsule.privacy import Vault
from capsule.replay import open_reviews, replay_impact
from capsule.signing import Signer
from capsule.verify import verify_ledger

CASE = "case-1001"


class NotEmpty(RuntimeError):
    pass


@dataclass(frozen=True)
class Walkthrough:
    connection: Connection
    owner: str
    """The address of the database's owner, the only one who could tamper with it."""
    context: Context
    signer: Signer
    vault: Vault
    archive: Any
    model: Model
    open_agent: Callable[[], AbstractContextManager[FraudAgent]]
    say: Callable[[str], None]
    samples: Path
    embedder: Embedder | None = None

    def run(self) -> None:
        if self.connection.execute("SELECT 1 FROM facts LIMIT 1").fetchone():
            raise NotEmpty("The demo needs an empty store")
        sample = json.loads((self.samples / "answers.json").read_text("utf-8"))
        self._decide(sample["alerts"])
        found = self._correct(sample["answers"]["changes"])
        self._replay(found)
        self._tamper()

    def _title(self, text: str) -> None:
        self.say(f"\n{text}\n{'-' * len(text)}")

    def _load(self, phase: Any) -> tuple[int, str]:
        ingester = Ingester(self.connection, self.archive, self.vault, self.signer, run_id=uuid4())
        sources = self.context.ingest_sources()
        added = load_phase(self.connection, ingester, sources, self.samples, phase)
        refresh(self.connection, self.context)
        return added, str(ingester.run_id)

    def _decide(self, alerts: list[dict[str, Any]]) -> None:
        self._title("1. An agent decides fraud alerts, and gets a signed receipt for every fact")
        added, _ = self._load("before")
        self.say(f"{added:,} bank records stored. {len(alerts)} alerts to decide")
        with self.open_agent() as agent:
            for number, alert in enumerate(read_alerts(alerts), start=1):
                agent.run(alert)
                if number % 15 == 0:
                    self.say(f"  {number} decided")
            waiting = agent.waiting()
            for progress in waiting:
                agent.answer(progress.case_id, approved=True, by="Demo")
        rows = self.connection.execute("SELECT outcome FROM decisions").fetchall()
        outcomes = Counter(row[0] for row in rows)
        self.say(", ".join(f"{count} {name}" for name, count in outcomes.most_common()))
        if waiting:
            self.say(f"The agent cannot block on its own: a person approved those {len(waiting)}")

    def _correct(self, planted: list[dict[str, Any]]) -> Impact:
        self._title("2. Late and corrected records arrive")
        added, run_id = self._load("after")
        self.say(f"{added} records arrived after the decisions they matter to")

        self._title(f"3. What did the agent know when it decided {CASE}?")
        decision = latest_decision(self.connection, CASE)
        self.say(as_text(explain(self.connection, decision, self.signer.verifier)))

        self._title("4. Which other decisions did those records reach?")
        started = time.perf_counter()
        found = of_facts(self.connection, positions_of(self.connection, run_id))
        took = time.perf_counter() - started
        self.say(
            f"They could reach {found.considered} decisions,"
            f" and {len(found.decisions)} of those had a fact wrong. Found in {took:.1f} seconds"
        )
        for cause, count in Counter(effect.cause for effect in found.effects).most_common():
            self.say(f"  {count} values because of {cause}")
        key = {(change["caseId"], name) for change in planted for name in change["features"]}
        got = {(effect.case_id, effect.feature) for effect in found.effects}
        self.say(
            f"Against the answer key: {len(key & got)} of {len(key)} planted effects found,"
            f" {len(key - got)} missed, {len(got - key)} wrongly flagged"
        )
        return found

    def _replay(self, found: Impact) -> None:
        self._title("5. Which of those decisions would change?")
        replays = replay_impact(
            self.connection, found.run_id, self.model, self.signer.verifier, embedder=self.embedder
        )
        results = Counter(replay.result for replay in replays)
        self.say(f"{results['same']} stay the same, {results['changed']} would change")
        if results["inconclusive"]:
            self.say(f"{results['inconclusive']} could not be repeated, so nothing is claimed")
        reviews = open_reviews(self.connection)
        moves = Counter(f"{one.original} -> {one.corrected[0]}" for one in reviews)
        for move, count in moves.most_common():
            self.say(f"  {count} {move}")
        self.say("Nothing was changed. Each one waits for a person")

    def _tamper(self) -> None:
        self._title("6. Someone with full database access edits one receipt")
        with psycopg.connect(self.owner, autocommit=True) as owner:
            row = owner.execute(
                "SELECT l.id, l.body FROM ledger l JOIN receipts r ON r.id = l.id"
                " WHERE r.case_id = %s ORDER BY l.number LIMIT 1",
                [CASE],
            ).fetchone()
            assert row is not None
            receipt, body = row
            changed = {**body, "customer_id": "C9999"}
            _overwrite(owner, receipt, changed)
            try:
                problems = verify_ledger(self.connection, self.signer.verifier)
            finally:
                _overwrite(owner, receipt, body)
        self.say(f"capsule verify finds {len(problems)} problems, starting with:")
        self.say(f"  {problems[0]}" if problems else "  NOTHING, which is a bug")
        left = verify_ledger(self.connection, self.signer.verifier)
        self.say(f"Put back as it was: {len(left)} problems")


def _overwrite(owner: Connection, receipt: Any, body: dict[str, Any]) -> None:
    """What the append-only triggers refuse, until an owner turns them off."""
    with owner.transaction():
        owner.execute("ALTER TABLE ledger DISABLE TRIGGER USER")
        owner.execute("UPDATE ledger SET body = %s WHERE id = %s", [Jsonb(body), receipt])
        owner.execute("ALTER TABLE ledger ENABLE TRIGGER USER")
