"""The recorded state of a context, so the next build can tell what changed."""

import json
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict

from capsule.canonical import digest
from capsule.definitions.models import Context, Feature
from capsule.definitions.sql import feature_sql


class Lock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str
    hash: str
    features: dict[str, str]
    """The hash of each feature's meaning: its definition and its SQL."""
    definition: dict[str, Any]

    @classmethod
    def of(cls, context: Context) -> Self:
        definition = context.model_dump(mode="json", by_alias=True)
        return cls(
            name=context.name,
            version=context.version,
            hash=digest(definition),
            features={name: feature_hash(name, f) for name, f in sorted(context.features.items())},
            definition=definition,
        )

    @classmethod
    def read(cls, path: Path) -> Self | None:
        return cls.model_validate_json(path.read_text("utf-8")) if path.exists() else None

    def text(self) -> str:
        return json.dumps(self.model_dump(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    @property
    def context(self) -> Context:
        return Context.model_validate(self.definition)


def feature_hash(name: str, feature: Feature) -> str:
    """Identifies how a value is calculated. Its allowed age does not change the calculation."""
    meaning = feature.model_dump(mode="json", by_alias=True, exclude={"max_age"})
    return digest({"name": name, "feature": meaning, "sql": feature_sql(feature)})
