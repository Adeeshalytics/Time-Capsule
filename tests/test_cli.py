import pytest
from typer.testing import CliRunner

from capsule.cli import app


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("quarantine release", ["--by", "--note"]),
        ("quarantine reject", ["--by", "--note"]),
        ("agent answer", ["--by", "--approve", "--api", "CAPSULE_API", "CAPSULE_MODEL"]),
    ],
)
def test_options_are_really_options(command: str, options: list[str]) -> None:
    shown = CliRunner().invoke(app, [*command.split(), "--help"], env={"COLUMNS": "200"})
    assert shown.exit_code == 0
    for option in options:
        assert option in shown.output
