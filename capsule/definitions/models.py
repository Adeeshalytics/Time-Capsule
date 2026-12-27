"""The YAML file that describes the context an agent may use."""

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

from capsule.ingest.records import COMMON, Source
from capsule.quality.checks import Check, Rule

_UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def _duration(value: object) -> object:
    if isinstance(value, str) and (match := re.fullmatch(r"([1-9]\d{0,4})([mhd])", value)):
        return timedelta(**{_UNITS[match[2]]: int(match[1])})
    raise ValueError("write a duration like 15m, 24h or 30d")


def _duration_text(value: timedelta) -> str:
    minutes = int(value.total_seconds()) // 60
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def _share(value: object) -> object:
    if isinstance(value, str) and (match := re.fullmatch(r"(\d{1,3}(?:\.\d+)?)%", value)):
        return Decimal(match[1]) / 100
    raise ValueError("write a share like 2%")


def _plain_name(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", value):
        raise ValueError("use up to 48 lower-case letters, digits and underscores")
    return value


type Duration = Annotated[
    timedelta, BeforeValidator(_duration), PlainSerializer(_duration_text, return_type=str)
]
type Share = Annotated[
    Decimal,
    BeforeValidator(_share),
    Field(ge=0, le=1),
    PlainSerializer(lambda share: f"{(share * 100).normalize():f}%", return_type=str),
]
type Name = Annotated[str, AfterValidator(_plain_name)]
type Label = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class CheckModel(_Strict):
    column: Name
    rule: Rule
    value: int | str | None = None
    values: tuple[str, ...] | None = None

    @model_validator(mode="after")
    def _has_what_the_rule_needs(self) -> Self:
        needs = {"in": "values", "present": None, "number": None}.get(self.rule, "value")
        given = {name for name in ("value", "values") if getattr(self, name) is not None}
        if given != ({needs} if needs else set()):
            raise ValueError(f"rule {self.rule} needs {needs or 'no value'}")
        if needs == "value":
            Decimal(str(self.value))
        return self


class SourceModel(_Strict):
    topic: str
    key: Name
    event_time: Name
    columns: dict[Name, Literal["text", "decimal"]]
    checks: tuple[CheckModel, ...] = ()
    max_bad_rows: Share = Field(default="2%", validate_default=True)


class Feature(_Strict):
    source: Name = Field(alias="from")
    compute: Literal["count", "avg", "count_distinct", "first_seen_within"]
    column: Name | None = None
    window: Duration
    max_age: Duration
    version: int = Field(default=1, ge=1)

    @property
    def reads_all_history(self) -> bool:
        """Whether a fact outside the window can still change the value."""
        return self.compute == "first_seen_within"

    @property
    def value_type(self) -> Literal["integer", "decimal", "boolean"]:
        match self.compute:
            case "avg":
                return "decimal"
            case "first_seen_within":
                return "boolean"
            case _:
                return "integer"


class Documents(_Strict):
    path: str
    top_k: int = Field(default=5, ge=1, le=50)


class Access(_Strict):
    features: Literal["all"] | tuple[Name, ...] = ()
    documents: tuple[Label, ...] = ()
    receipts: Literal["read"] | None = None


class Context(_Strict):
    api_version: Literal["context/v1"] = Field(alias="apiVersion")
    name: Label
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    entity: Literal["customer_id"]
    sources: dict[Name, SourceModel]
    features: dict[Name, Feature]
    documents: dict[Label, Documents] = {}
    access: dict[Label, Access] = {}
    personal_data: tuple[Name, ...] = ()

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        problems = [*self._source_problems(), *self._feature_problems(), *self._access_problems()]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _source_problems(self) -> list[str]:
        problems = []
        known = {column for source in self.sources.values() for column in source.columns}
        for name in self.personal_data:
            if name not in known:
                problems.append(f"personal_data: no source has a column {name}")
        topics = [source.topic for source in self.sources.values()]
        if len(set(topics)) != len(topics):
            problems.append("sources: two sources share a topic")
        for name, source in self.sources.items():
            reserved = COMMON | {source.key, source.event_time}
            if source.key == source.event_time or COMMON & {source.key, source.event_time}:
                problems.append(f"{name}: key and event_time must be columns of their own")
            for column in sorted(source.columns.keys() & reserved):
                problems.append(f"{name}: {column} is already built in")
            for check in source.checks:
                if check.column not in source.columns:
                    problems.append(f"{name}: check on unknown column {check.column}")
                elif check.column in self.personal_data:
                    problems.append(f"{name}: {check.column} is encrypted before checks run")
        return problems

    def _feature_problems(self) -> list[str]:
        problems = []
        for name, feature in self.features.items():
            if feature.source not in self.sources:
                problems.append(f"{name}: unknown source {feature.source}")
                continue
            columns = self.sources[feature.source].columns
            if (feature.column is None) != (feature.compute == "count"):
                needs = "no column" if feature.compute == "count" else "a column"
                problems.append(f"{name}: {feature.compute} needs {needs}")
            elif feature.column is not None and feature.column not in columns:
                problems.append(f"{name}: unknown column {feature.column}")
            elif feature.compute == "avg" and columns[feature.column or ""] != "decimal":
                problems.append(f"{name}: avg needs a decimal column")
            if feature.column in self.personal_data:
                problems.append(f"{name}: {feature.column} is personal data")
        return problems

    def _access_problems(self) -> list[str]:
        problems = []
        for caller, access in self.access.items():
            if access.features != "all":
                for name in access.features:
                    if name not in self.features:
                        problems.append(f"access for {caller}: unknown feature {name}")
            for name in access.documents:
                if name not in self.documents:
                    problems.append(f"access for {caller}: unknown documents {name}")
        return problems

    def features_for(self, caller: str) -> frozenset[str]:
        access = self.access.get(caller, Access())
        return frozenset(self.features if access.features == "all" else access.features)

    def reads_receipts(self, caller: str) -> bool:
        return self.access.get(caller, Access()).receipts == "read"

    def ingest_sources(self) -> list[Source]:
        return [
            Source(
                name=name,
                topic=source.topic,
                key=source.key,
                event_time=source.event_time,
                columns=frozenset(source.columns),
                personal=frozenset(self.personal_data) & source.columns.keys(),
                checks=_checks(source, self.personal_data),
                max_bad_rows=source.max_bad_rows,
            )
            for name, source in self.sources.items()
        ]


def _checks(source: SourceModel, personal: tuple[str, ...]) -> tuple[Check, ...]:
    """The written checks, then one for each decimal column, so the SQL can always read it."""
    written = [
        Check(c.column, c.rule, c.values if c.rule == "in" else c.value) for c in source.checks
    ]
    numbers = [
        Check(name, "number")
        for name, kind in source.columns.items()
        if kind == "decimal" and name not in personal
    ]
    return (*written, *numbers)


class _UniqueKeys(yaml.SafeLoader):
    """Plain YAML silently keeps the last of two equal keys, which would hide a mistake."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        repeated = {key for key in keys if keys.count(key) > 1}
        if repeated:
            raise ValueError(f"{', '.join(map(str, repeated))} is defined twice")
        return super().construct_mapping(node, deep)


def load(path: Path) -> Context:
    with path.open(encoding="utf-8") as file:
        return Context.model_validate(yaml.load(file, Loader=_UniqueKeys))
