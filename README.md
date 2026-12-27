# Time Capsule

Time Capsule gives AI agents governed, up-to-date facts, and can later prove exactly what an agent
knew when it made a decision. When a late or corrected record arrives, it finds the past decisions
that record affects and shows which of them would change.

The demo is a fraud-alert agent working on synthetic bank data. No bank is involved.

**Status:** early development.

## Development

Requires [uv](https://docs.astral.sh/uv/) and Docker.

```sh
docker compose up --detach --wait
uv sync
uv run capsule init
uv run pytest -n auto -m "not kafka"
```

`docker compose --profile full up --detach --wait` adds Kafka and the mock bank, which the remaining
tests need. Ports can be moved with the `CAPSULE_*_PORT` variables in `compose.yaml`.
