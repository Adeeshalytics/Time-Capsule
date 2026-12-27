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
uv run pytest -n auto
```

`uv run pytest -m "not database"` skips the tests that need Docker. Set `CAPSULE_DB_PORT` to move the
database off port 5434, and `CAPSULE_DATABASE_URL` to match.
