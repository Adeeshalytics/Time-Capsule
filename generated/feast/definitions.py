# Generated from fraud-context 1.1.0. Do not edit.
from datetime import timedelta

from feast import Entity, FeatureView, Field, ValueType
from feast.infra.offline_stores.contrib.postgres_offline_store.postgres_source import (
    PostgreSQLSource,
)
from feast.types import Bool, Int64, String

customer = Entity(
    name="customer", join_keys=["customer_id"], value_type=ValueType.STRING
)

avg_amount_30d = FeatureView(
    name="avg_amount_30d_v1",
    description="Average amount_lkr of transactions in the last 30d",
    entities=[customer],
    ttl=timedelta(minutes=1440),
    schema=[
        Field(name="value", dtype=String),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="avg_amount_30d_v1_source",
        query="""
            SELECT customer_id, value::text AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'avg_amount_30d' AND definition_hash = 'd5904a0213992f87e41dd875e38c10b35f676dd681d8cedbc0e6a059ed3cb635'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "d5904a0213992f87e41dd875e38c10b35f676dd681d8cedbc0e6a059ed3cb635"},
)

countries_7d = FeatureView(
    name="countries_7d_v1",
    description="Number of different country values in transactions in the last 7d",
    entities=[customer],
    ttl=timedelta(minutes=1440),
    schema=[
        Field(name="value", dtype=Int64),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="countries_7d_v1_source",
        query="""
            SELECT customer_id, value::bigint AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'countries_7d' AND definition_hash = '5879b3314873b470eab4a408284d26ce0aacab74bda09fa8c940eee20e2c9ab5'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "5879b3314873b470eab4a408284d26ce0aacab74bda09fa8c940eee20e2c9ab5"},
)

new_device = FeatureView(
    name="new_device_v1",
    description="Whether any device_id in devices was first seen in the last 1d",
    entities=[customer],
    ttl=timedelta(minutes=15),
    schema=[
        Field(name="value", dtype=Bool),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="new_device_v1_source",
        query="""
            SELECT customer_id, value::boolean AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'new_device' AND definition_hash = 'bae221234bc6706de6fe45e7e99e0eef6d7f10021748f8938592b0ef249cc86d'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "bae221234bc6706de6fe45e7e99e0eef6d7f10021748f8938592b0ef249cc86d"},
)

txn_count_24h = FeatureView(
    name="txn_count_24h_v1",
    description="Number of transactions in the last 1d",
    entities=[customer],
    ttl=timedelta(minutes=15),
    schema=[
        Field(name="value", dtype=Int64),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="txn_count_24h_v1_source",
        query="""
            SELECT customer_id, value::bigint AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'txn_count_24h' AND definition_hash = '70352efc0b5bffd379d843693204100fcc2c636ec385f237f7f22b1ce71f782a'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "70352efc0b5bffd379d843693204100fcc2c636ec385f237f7f22b1ce71f782a"},
)

FEATURE_VIEWS = [
    avg_amount_30d,
    countries_7d,
    new_device,
    txn_count_24h,
]
