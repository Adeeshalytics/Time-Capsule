#!/bin/sh
# Measure a running API that has the sample data. Start it with a high CAPSULE_REQUESTS_PER_MINUTE.
set -eu
api=${1:-http://host.docker.internal:8000}
python tests/load/receipt_cost.py
docker run --rm -i --add-host host.docker.internal:host-gateway -e API="$api" \
  -e TOKEN="$(capsule token fraud-agent --scope context:read)" \
  "grafana/k6:${K6_VERSION:-2.4.0}" run --quiet - < tests/load/context.js
