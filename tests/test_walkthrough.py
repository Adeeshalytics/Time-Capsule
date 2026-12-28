import json
import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from capsule.agents.client import ContextClient
from capsule.agents.fraud import build
from capsule.agents.model import RulesModel
from capsule.agents.run import FraudAgent
from capsule.api.app import Services, create_app
from capsule.database import Connection
from capsule.policies import WordHashes, add_version, apply_access, read_policy
from capsule.privacy import Vault
from capsule.signing import Signer
from capsule.verify import verify_ledger
from capsule.walkthrough import NotEmpty, Walkthrough
from tests.api.conftest import services  # noqa: F401
from tests.api.helpers import headers
from tests.features.helpers import CONTEXT
from tests.ingest.helpers import MemoryArchive

pytestmark = pytest.mark.database


def test_the_demo_tells_the_truth(
    services: Services,  # noqa: F811
    connection: Connection,
    signer: Signer,
    fresh_url: str,
    tmp_path: Path,
) -> None:
    for path in sorted(Path("policies").glob("*.md")):
        add_version(connection, read_policy(path), WordHashes())
    apply_access(connection, CONTEXT)
    # A few of each kind keep this quick. Every planted effect must still be found.
    sample = json.loads(Path("samples/answers.json").read_text("utf-8"))
    sample["alerts"] = sample["alerts"][::6]
    kept = {alert["caseId"] for alert in sample["alerts"]}
    changes = [one for one in sample["answers"]["changes"] if one["caseId"] in kept]
    sample["answers"]["changes"] = changes
    for phase in ("before", "after"):
        shutil.copytree(Path("samples", phase), tmp_path / phase)
    (tmp_path / "answers.json").write_text(json.dumps(sample), "utf-8")

    said: list[str] = []
    with TestClient(create_app(services)) as http:
        http.headers["Authorization"] = headers()["Authorization"]
        agent = FraudAgent(build(ContextClient(cast(Any, http)), RulesModel(), InMemorySaver()))
        story = Walkthrough(
            connection=connection,
            owner=fresh_url,
            context=CONTEXT,
            signer=signer,
            vault=Vault(Vault.new_master_key()),
            archive=MemoryArchive(),
            model=RulesModel(),
            open_agent=lambda: nullcontext(agent),
            say=said.append,
            samples=tmp_path,
        )
        story.run()
        with pytest.raises(NotEmpty):
            story.run()

    text = "\n".join(said)
    effects = sum(len(change["features"]) for change in changes)
    assert effects > 5
    assert f"{effects} of {effects} planted effects found, 0 missed, 0 wrongly flagged" in text
    assert "was changed after it was signed" in text
    assert "Put back as it was: 0 problems" in text
    assert verify_ledger(connection, signer.verifier) == []
