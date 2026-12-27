import json
import runpy
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from capsule.cli import app
from capsule.definitions import load
from capsule.generate import build, stale, write
from tests.definitions.helpers import FRAUD, ROOT

CONTEXT = load(FRAUD)


def test_generated_files_in_the_repository_are_current() -> None:
    assert stale(CONTEXT, ROOT / "generated") == []


def test_another_process_gives_identical_files() -> None:
    code = (
        "import json, sys; from pathlib import Path; from capsule.definitions import load;"
        "from capsule.generate import build; print(json.dumps(build(load(Path(sys.argv[1])))))"
    )
    output = subprocess.run(
        [sys.executable, "-c", code, str(FRAUD)], capture_output=True, check=True, cwd=ROOT
    )
    assert json.loads(output.stdout) == build(CONTEXT)


def test_stale_and_leftover_files_are_found_and_fixed(tmp_path: Path) -> None:
    write(CONTEXT, tmp_path)
    (tmp_path / "sql" / "old.sql").write_text("SELECT 1")
    (tmp_path / "mcp" / "tools.json").write_text("[]")
    assert stale(CONTEXT, tmp_path) == ["mcp/tools.json", "sql/old.sql"]
    write(CONTEXT, tmp_path)
    assert stale(CONTEXT, tmp_path) == []


def test_the_python_client() -> None:
    client = runpy.run_path(str(ROOT / "generated" / "python" / "fraud_context.py"))
    facts = client["FraudContext"].from_features({"avg_amount_30d": "12.50", "new_device": False})
    assert facts.avg_amount_30d == Decimal("12.50")
    assert facts.new_device is False
    assert facts.txn_count_24h is None


def test_the_feast_definitions_load() -> None:
    views = runpy.run_path(str(ROOT / "generated" / "feast" / "definitions.py"))["FEATURE_VIEWS"]
    assert [view.name for view in views] == [f"{name}_v1" for name in sorted(CONTEXT.features)]


def test_tools_only_exist_for_callers_with_data() -> None:
    tools = json.loads(build(CONTEXT)["mcp/tools.json"])
    assert [tool["name"] for tool in tools] == ["get_fraud_context_for_fraud_agent"]


def test_the_command_line_blocks_a_breaking_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(CONTEXT, tmp_path / "old")
    edited = tmp_path / "edited.yaml"
    edited.write_text(FRAUD.read_text("utf-8").replace("window: 7d", "window: 5d"), "utf-8")
    lock = str(tmp_path / "old" / "context.lock.json")
    run = CliRunner().invoke
    monkeypatch.setenv("CAPSULE_CONTEXT", str(FRAUD))
    assert run(app, ["diff", lock]).exit_code == 0
    monkeypatch.setenv("CAPSULE_CONTEXT", str(edited))
    result = run(app, ["diff", lock])
    assert result.exit_code == 1
    assert "breaking: countries_7d: window changed" in result.output
    monkeypatch.setenv("CAPSULE_GENERATED", str(tmp_path / "old"))
    assert run(app, ["build", "--check"]).exit_code == 1
