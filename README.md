# Time Capsule

Time Capsule gives AI agents governed, up-to-date facts, and can later prove exactly what an agent
knew when it made a decision. When a late or corrected record arrives, it finds the past decisions
that record affects and shows which of them would change.

The demo is a fraud-alert agent working on synthetic bank data. No bank is involved.

**Status:** early development.

## Try it

Requires [uv](https://docs.astral.sh/uv/) and Docker.

```sh
docker compose up --detach --wait
uv sync
uv run capsule init
uv run capsule policies load
uv run capsule ingest samples before
uv run capsule features
uv run capsule serve
```

In a second terminal, decide the alerts, let the late data arrive, and look at one decision again:

```sh
uv run capsule agent run samples/answers.json
uv run capsule ingest samples after
uv run capsule explain case-1001
```

Loading the late data prints a run ID. Give it to `capsule impact` to list every decision it affects,
and use `capsule verify` to check that nothing stored was changed:

```sh
uv run capsule impact <run ID>
uv run capsule replay <impact run ID>
uv run capsule review list
uv run capsule verify
```

A replay first runs each decision again with the original facts. Only if that repeats the original
decision every time is it run with the corrected facts, and only a changed decision goes to review.

The agent uses fixed rules by default, so it gives the same answers every time. `--model` takes any
LangChain chat model instead, such as `ollama:qwen3:4b`. Set `LANGSMITH_TRACING` or
`OTEL_EXPORTER_OTLP_ENDPOINT` to trace it.

## Development

```sh
uv run pytest -n auto -m "not kafka"
```

`docker compose --profile full up --detach --wait` adds Kafka, the mock bank, Keycloak and
lineage, which the remaining tests need. Ports can be moved with the `CAPSULE_*_PORT` variables in `compose.yaml`.
