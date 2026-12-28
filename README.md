# Time Capsule

Time Capsule gives AI agents governed, up-to-date facts, and can later prove exactly what an agent
knew when it made a decision. When a late or corrected record arrives, it finds the past decisions
that record affects and shows which of them would change.

The demo is a fraud-alert agent working on synthetic bank data. No bank is involved.

## Try it

With Docker and a clone of this repository:

```sh
docker compose run --rm demo
```

An agent decides 90 fraud alerts, 80 late or corrected records arrive, and the demo shows what the
agent knew at the time, which decisions the records reach, and which would change. Then it edits a
stored receipt to show that `capsule verify` notices. It takes about a minute once the image is
built, and ends with a link to the review screen, where you can move through time and resolve a case.
Remove everything with `docker compose --profile demo down --volumes`.

## Step by step

Requires [uv](https://docs.astral.sh/uv/) as well.

```sh
docker compose up --detach --wait
uv sync
uv run capsule init
uv run capsule policies load
uv run capsule ingest samples before
uv run capsule features
uv run capsule serve
```

Two of the features are only served for 15 minutes after `capsule features`, so run it again after a
break. In a second terminal, decide the alerts, let the late data arrive, and look at one decision again:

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

`capsule anchor` saves the latest hashes in locked storage. From then on, `capsule verify` also
notices if the end of the history was cut off or the whole chain was rewritten.

Ask about a case in plain words. Every answer cites the signed receipt it came from:

```sh
uv run capsule auditor ask "why was case 1001 cleared?"
```

`capsule auditor serve` answers other agents over A2A, and `capsule auditor tools` offers the same
records as read-only MCP tools.

A replay first runs each decision again with the original facts. Only if that repeats the original
decision every time is it run with the corrected facts, and only a changed decision goes to review.

The agent uses fixed rules by default, so it gives the same answers every time. `--model` takes any
LangChain chat model instead, such as `ollama:qwen3:4b`. Set `LANGSMITH_TRACING` or
`OTEL_EXPORTER_OTLP_ENDPOINT` to trace it.

### Review screen

```sh
(cd review-ui && npm ci && npm run build)
uv run capsule review open
```

Restart `capsule serve` after the first build. A reviewer moves through time to see when the records
stopped matching what the agent was given, then keeps the decision or reopens the case.

### Recall notices

Systems that act on decisions can register with `POST /v1/subscriptions`. They get a signed notice
when a correction puts a decision in question, and another when a person has reviewed it.
`capsule worker` sends them, but only to hosts listed in `CAPSULE_NOTICE_HOSTS`. Receivers check
each one with the public key from their subscription:

```python
from capsule.notices import check_notice

notice_id = check_notice(public_key, request.headers, body)
```

## Kubernetes

```sh
helm install capsule deploy/helm/time-capsule --namespace capsule --create-namespace \
  --set demo.enabled=true
```

`demo.enabled` adds a database and storage inside the cluster and plays the demo. For real use, leave
it off and give `existingSecret` and `storage.endpoint`, as described in
[values.yaml](deploy/helm/time-capsule/values.yaml). Only the setup job gets the database owner's
address. `monitoring.enabled` adds metrics, alerts and a Grafana dashboard for the Prometheus operator.

[deploy/terraform](deploy/terraform) creates a demo server on AWS that has no open ports.

### Without internet

[bundle.sh](deploy/offline/bundle.sh) packs Kubernetes, the images and the chart into one folder.
[install.sh](deploy/offline/install.sh) refuses to install if a signature or hash is wrong, or if a
file was added. [test.sh](deploy/offline/test.sh) proves it on a machine with no internet, in CI.

### Releases

A `v*` tag builds x86 and ARM images, scans them, and publishes them with an SBOM, the chart and
Cosign signatures. To check an image:

```sh
cosign verify ghcr.io/adeeshalytics/time-capsule:0.1.1 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github\.com/Adeeshalytics/Time-Capsule/'
```

## Results

Measured on synthetic data with a known answer key. CI repeats the first three on every change.

| | |
| --- | --- |
| Changed values found after 80 late or corrected records | 90 of 90, none missed, none wrongly flagged |
| Decisions that would change, of 60 affected | 30, all sent to a person |
| Random histories in which new facts never changed a past view | 2,000 on each run |
| Added time to save a signed receipt | 17 ms at the median (28.5 ms against 11.2 ms) |
| Requests per second with 1, 8 and 32 callers | 12, 24 and 29, with none failing |

The last two come from [tests/load](tests/load) on a laptop with Docker Desktop.

## Limits

- **One writer.** Receipts form a single chain, so they are saved one at a time, which limits the
  request rate above.
- **Rules by default.** The results use a fixed-rules agent. They show that the pipeline works, and say
  nothing about how a language model would behave. No real model has been measured yet.
- **Replay needs the same version.** A decision made by one release is reported as inconclusive by the
  next, because the difference could come from the code.
- **Full control defeats it.** Someone with both the signing key and the database could rewrite the
  chain. Only the anchors in locked storage would then show it.
- **One signing key per store.** The key decides which anchors belong to a store, so two stores must not
  share one. It cannot be replaced yet.
- **Not everything is signed.** `capsule verify` covers facts, receipts, decisions, answers about the
  past and review outcomes, with the values and policy text they show. Impact and replay results,
  policy dates, access grants and quarantined records are not.
- **Synthetic only.** No bank has used it, and the Terraform files have not been applied.

## AI assistance

Claude, by Anthropic, wrote the code, tests and documentation, working from the author's project plan.

## Development

```sh
uv run pytest -n auto -m "not kafka"
cd review-ui && npm test
```

`docker compose --profile full up --detach --wait` adds Kafka, the mock bank, Keycloak and
lineage, which the remaining tests need. Ports can be moved with the `CAPSULE_*_PORT` variables in `compose.yaml`.

## License

[Apache 2.0](LICENSE)
