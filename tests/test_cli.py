import base64
from typing import Any

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from capsule.cli import app
from capsule.database import Connection
from capsule.privacy import Vault
from capsule.signing import Signer
from tests.explain.test_explain import payment
from tests.history.helpers import add


@pytest.mark.parametrize(
    ("path", "options"),
    [
        ("quarantine release", {"--by", "--note"}),
        ("quarantine reject", {"--by", "--note"}),
        ("agent answer", {"--by", "--approve", "--api", "--model"}),
    ],
)
def test_options_are_really_options(path: str, options: set[str]) -> None:
    command: Any = get_command(app)
    for name in path.split():
        command = command.commands[name]
    assert options <= {option for parameter in command.params for option in parameter.opts}
    settings = {p.name: p.envvar for p in command.params}
    assert settings.get("api", "CAPSULE_API") == "CAPSULE_API"


@pytest.mark.database
def test_a_mistyped_customer_is_not_reported_as_erased(
    connection: Connection, fresh_url: str, signer: Signer, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, key in [
        ("CAPSULE_MASTER_KEY", Vault.new_master_key()),
        ("CAPSULE_SIGNING_KEY", signer.key.private_bytes_raw()),
    ]:
        monkeypatch.setenv(name, base64.b64encode(key).decode())
    monkeypatch.setenv("CAPSULE_DATABASE_URL", fresh_url)
    monkeypatch.setenv("CAPSULE_APP_DATABASE_URL", fresh_url)
    add(connection, signer, payment("t1", 60))

    def erase(customer: str) -> tuple[int, str]:
        result = CliRunner().invoke(app, ["erase", customer, "--yes"])
        return result.exit_code, result.output.strip()

    assert erase("C1") == (1, "No such customer, so nothing was erased")
    assert connection.execute("SELECT count(*) FROM customer_keys").fetchone() == (0,)
    assert erase("c1") == (0, "Erased. Receipts still verify")
    assert erase("c1") == (0, "Already erased")
