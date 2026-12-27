from typing import Any

import pytest
from typer.main import get_command

from capsule.cli import app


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
