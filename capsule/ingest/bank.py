from capsule.ingest.records import Source

SOURCES = [
    Source(
        name="customers",
        topic="bank.customers",
        key="profile_id",
        event_time="updated_at",
        columns=frozenset({"name", "phone", "account_number", "segment"}),
        personal=frozenset({"name", "phone", "account_number"}),
    ),
    Source(
        name="devices",
        topic="bank.devices",
        key="device_event_id",
        event_time="seen_at",
        columns=frozenset({"device_id"}),
    ),
    Source(
        name="transactions",
        topic="bank.transactions",
        key="transaction_id",
        event_time="occurred_at",
        columns=frozenset({"amount", "currency", "amount_lkr", "country", "merchant"}),
    ),
]
