"""Serving the latest values through Feast's PostgreSQL online store."""

import runpy
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pandas as pd
from feast import FeatureStore, RepoConfig
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from capsule.database import Connection
from capsule.definitions import Context
from capsule.features import FeatureValue
from capsule.receipts.serve import explained

SCHEMA = "feast"


@dataclass(frozen=True)
class Online:
    value: str | None
    value_id: UUID


@dataclass(frozen=True)
class FeastValues:
    store: Any
    context: Context

    @classmethod
    def open(cls, url: str, context: Context, generated: Path) -> "FeastValues":
        """Connect to Feast and make its definitions match the generated ones."""
        database = {name: str(value) for name, value in conninfo_to_dict(url).items()}
        login = f"{database['user']}:{database['password']}"
        place = f"{database['host']}:{database.get('port', 5432)}/{database['dbname']}"
        postgres = {
            "type": "postgres",
            "host": database["host"],
            "port": int(database.get("port", 5432)),
            "database": database["dbname"],
            "db_schema": SCHEMA,
            "user": database["user"],
            "password": database["password"],
            "sslmode": database.get("sslmode", "prefer"),
        }
        store = FeatureStore(
            config=RepoConfig(
                project="time_capsule",
                provider="local",
                registry={
                    "registry_type": "sql",
                    "path": f"postgresql+psycopg://{login}@{place}",
                    "cache_ttl_seconds": 60,
                    "sqlalchemy_config_kwargs": {
                        "connect_args": {"options": f"-c search_path={SCHEMA}"}
                    },
                },
                offline_store=postgres,
                online_store=postgres,
                entity_key_serialization_version=3,
            )
        )
        definitions = runpy.run_path(str(generated / "feast" / "definitions.py"))
        store.apply([definitions["customer"], *definitions["FEATURE_VIEWS"]])
        return cls(store, context)

    def load_new(self, connection: Connection, hashes: dict[str, str]) -> int:
        """Send each newest value Feast does not have yet. A crash in between sends it again."""
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(7203114, 2)")
            with connection.cursor(row_factory=dict_row) as cursor:
                rows = cursor.execute(
                    "SELECT * FROM (SELECT DISTINCT ON (customer_id, definition_hash) *"
                    "  FROM feature_values WHERE definition_hash = ANY(%s)"
                    "  ORDER BY customer_id, definition_hash, known_up_to DESC,"
                    "           happened_before DESC) AS newest"
                    " WHERE NOT EXISTS"
                    "  (SELECT 1 FROM feature_loads l WHERE l.value_id = newest.id)",
                    [list(hashes.values())],
                ).fetchall()
            for feature in sorted({row["feature"] for row in rows}):
                chosen = [row for row in rows if row["feature"] == feature]
                self.store.write_to_online_store(self._view(feature), df=self._frame(chosen))
            connection.execute(
                "INSERT INTO feature_loads (value_id) SELECT unnest(%s::uuid[])",
                [[row["id"] for row in rows]],
            )
        return len(rows)

    def read(self, customer_id: str, features: Collection[str]) -> dict[str, Online]:
        """What Feast has now. A feature it has never been sent is left out."""
        if not features:
            return {}
        names = sorted(features)
        answer = self.store.get_online_features(
            features=[
                f"{self._view(name)}:{field}"
                for name in names
                for field in ("value", "feature_value_id")
            ],
            entity_rows=[{"customer_id": customer_id}],
            full_feature_names=True,
        ).to_dict()
        found = {}
        for name in names:
            value_id = answer[f"{self._view(name)}__feature_value_id"][0]
            if value_id is not None:
                value = answer[f"{self._view(name)}__value"][0]
                found[name] = Online(_as_text(value), UUID(value_id))
        return found

    def latest(
        self, connection: Connection, customer_id: str, hashes: Mapping[str, str]
    ) -> dict[str, FeatureValue]:
        """What Feast has now, matched with the calculations behind it."""
        online = self.read(customer_id, hashes.keys())
        return explained(connection, {n: (o.value, o.value_id) for n, o in online.items()})

    def _view(self, feature: str) -> str:
        return f"{feature}_v{self.context.features[feature].version}"

    def _frame(self, rows: list[dict[str, Any]]) -> pd.DataFrame:
        kind = self.context.features[rows[0]["feature"]].value_type
        return pd.DataFrame(
            {
                "customer_id": [row["customer_id"] for row in rows],
                "value": pd.Series(
                    [_as_type(row["value"], kind) for row in rows],
                    dtype={"integer": "Int64", "boolean": "boolean", "decimal": "object"}[kind],
                ),
                "feature_value_id": [str(row["id"]) for row in rows],
                "happened_before": [row["happened_before"] for row in rows],
                "calculated_at": [row["calculated_at"] for row in rows],
            }
        )


def _as_type(value: str | None, kind: str) -> object:
    if value is None or kind == "decimal":
        return value
    return int(value) if kind == "integer" else value == "true"


def _as_text(value: object) -> str | None:
    if value is None:
        return None
    return str(value).lower() if isinstance(value, bool) else str(value)
