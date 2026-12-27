"""Everything produced from one context file. The same file always gives the same bytes."""

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, StrictUndefined

from capsule.definitions.lock import Lock
from capsule.definitions.models import Context, Feature
from capsule.definitions.sql import feature_sql

PYTHON_TYPES = {"integer": "int", "decimal": "Decimal", "boolean": "bool"}
TYPESCRIPT_TYPES = {"integer": "number", "decimal": "string", "boolean": "boolean"}
FEAST_TYPES = {"integer": "Int64", "decimal": "String", "boolean": "Bool"}
JSON_TYPES = {"integer": "integer", "decimal": "string", "boolean": "boolean"}


def build(context: Context) -> dict[str, str]:
    """File contents by path, relative to the output folder."""
    templates = Environment(
        loader=PackageLoader("capsule.generate"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        autoescape=False,
    )
    lock = Lock.of(context)
    module = context.name.replace("-", "_")
    values: dict[str, Any] = {
        "context": context,
        "lock": lock,
        "class_name": "".join(part.title() for part in context.name.split("-")),
        "features": sorted(context.features.items()),
        "python_types": PYTHON_TYPES,
        "typescript_types": TYPESCRIPT_TYPES,
        "feast_types": FEAST_TYPES,
        "feast_imports": sorted(
            {FEAST_TYPES[f.value_type] for f in context.features.values()} | {"String"}
        ),
        "describe": describe,
    }

    def render(name: str) -> str:
        return templates.get_template(name).render(values)

    return {
        **{f"sql/{name}.sql": feature_sql(f) for name, f in sorted(context.features.items())},
        "feast/definitions.py": render("feast.py.jinja"),
        f"python/{module}.py": render("client.py.jinja"),
        f"typescript/{module}.ts": render("client.ts.jinja"),
        "mcp/tools.json": _json(_tools(context)),
        "context.lock.json": lock.text(),
    }


def write(context: Context, folder: Path) -> None:
    """Write every generated file and remove ones no longer produced."""
    files = build(context)
    for path in _existing(folder) - files.keys():
        (folder / path).unlink()
    for name, content in files.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")


def stale(context: Context, folder: Path) -> list[str]:
    """Paths that differ from what the context file produces now."""
    files = build(context)
    different = {
        name
        for name, content in files.items()
        if not (folder / name).exists() or (folder / name).read_bytes() != content.encode()
    }
    return sorted(different | (_existing(folder) - files.keys()))


def describe(name: str, feature: Feature) -> str:
    window = Feature.model_dump(feature, mode="json")["window"]
    column, source = feature.column, feature.source
    match feature.compute:
        case "count":
            return f"Number of {source} in the last {window}"
        case "avg":
            return f"Average {column} of {source} in the last {window}"
        case "count_distinct":
            return f"Number of different {column} values in {source} in the last {window}"
        case "first_seen_within":
            return f"Whether any {column} in {source} was first seen in the last {window}"


def _tools(context: Context) -> list[dict[str, Any]]:
    """One tool for each caller, listing only what that caller may see."""
    tools = []
    for caller, access in sorted(context.access.items()):
        allowed = context.features_for(caller)
        if not allowed:
            continue
        properties = {
            name: {
                "type": [JSON_TYPES[feature.value_type], "null"],
                "description": describe(name, feature),
            }
            for name, feature in sorted(context.features.items())
            if name in allowed
        }
        tools.append(
            {
                "name": f"get_{context.name.replace('-', '_')}_for_{caller.replace('-', '_')}",
                "description": (
                    "Get governed facts about one customer for one case. Every call is recorded in"
                    " a signed receipt. A null value is missing or too old; never treat it as zero."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "customer_id": {"type": "string"},
                        "case_id": {"type": "string"},
                        "step": {"type": "string"},
                    }
                    | ({"policy_question": {"type": "string"}} if access.documents else {}),
                    "required": ["customer_id", "case_id", "step"],
                    "additionalProperties": False,
                },
                "outputSchema": {
                    "type": "object",
                    "properties": {
                        "receipt_id": {"type": "string"},
                        "features": {"type": "object", "properties": properties},
                        "passages": {"type": "array", "items": {"type": "object"}},
                    },
                    "required": ["receipt_id", "features"],
                },
            }
        )
    return tools


def _existing(folder: Path) -> set[str]:
    return {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _json(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"
