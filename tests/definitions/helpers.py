from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parents[2]
FRAUD = ROOT / "contexts" / "fraud.yaml"


def definition() -> dict[str, Any]:
    whole: dict[str, Any] = yaml.safe_load(FRAUD.read_text("utf-8"))
    return whole
