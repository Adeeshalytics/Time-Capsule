from importlib.metadata import version
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from capsule.agents.fraud import NAME, POLICY_QUESTION, VERSION
from capsule.agents.model import Alert, RulesModel, guarded
from capsule.agents.run import read_alerts
from capsule.database import Connection
from capsule.demo import load_phase
from capsule.features import refresh
from capsule.ingest.pipeline import Ingester
from capsule.privacy import Vault
from capsule.receipts import DecisionInput, StoredValues, record_decision, serve
from capsule.signing import Signer
from tests.features.helpers import ANSWERS, CONTEXT, SAMPLES
from tests.ingest.helpers import SOURCES, MemoryArchive

ALERTS = read_alerts(ANSWERS["alerts"])
CHANGES = ANSWERS["answers"]["changes"]
PLANTED = {(change["caseId"], feature) for change in CHANGES for feature in change["features"]}
_VAULT = Vault(Vault.new_master_key())


def load(connection: Connection, signer: Signer, phase: Any) -> str:
    """Load part of the sample and return its run ID."""
    ingester = Ingester(connection, MemoryArchive(), _VAULT, signer, uuid4())
    load_phase(connection, ingester, SOURCES, Path(SAMPLES), phase)
    return str(ingester.run_id)


def decide_alert(connection: Connection, signer: Signer, alert: Alert) -> UUID:
    """What the fraud agent does, without the API in between."""
    receipt = serve(
        connection,
        CONTEXT,
        StoredValues(),
        signer,
        caller="fraud-agent",
        case_id=alert.case_id,
        step="triage",
        customer_id=alert.customer_id,
        policy_question=POLICY_QUESTION,
    )
    model = RulesModel()
    features = {item.name: item.typed(CONTEXT) for item in receipt.items}
    passages = [{"id": str(p.id), "section": p.section} for p in receipt.passages]
    judged = guarded(model, alert, features, passages)
    decision = DecisionInput(
        case_id=alert.case_id,
        outcome=judged.outcome,
        reason=judged.reason,
        receipt_ids=[receipt.id],
        agent=NAME,
        agent_version=VERSION,
        model=model.name,
        prompt_hash=model.prompt_hash,
        code_version=version("time-capsule"),
        inputs=alert.model_dump(),
        citations=judged.citations,
    )
    return record_decision(connection, signer, caller="fraud-agent", decision=decision)[0]


def decide_all(connection: Connection, signer: Signer) -> dict[UUID, str]:
    refresh(connection, CONTEXT)
    return {decide_alert(connection, signer, alert): alert.case_id for alert in ALERTS}
