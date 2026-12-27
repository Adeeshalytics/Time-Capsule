"""OpenLineage events, so the path from a bank file to a feature can be drawn."""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from openlineage.client import OpenLineageClient
from openlineage.client.event_v2 import (
    InputDataset,
    Job,
    OutputDataset,
    Run,
    RunEvent,
    RunState,
)
from openlineage.client.transport.http import HttpConfig, HttpTransport
from openlineage.client.uuid import generate_new_uuid

NAMESPACE = "time-capsule"
PAUSE_AFTER_FAILURE = 60.0
log = logging.getLogger(__name__)


@dataclass
class Lineage:
    client: Any = None
    _paused_until: float = field(default=0.0, init=False)

    @classmethod
    def to(cls, url: str | None) -> "Lineage":
        if url is None:
            return cls()
        transport = HttpTransport(HttpConfig(url=url, timeout=2, retry={"total": 0}))
        return cls(OpenLineageClient(transport=transport))

    def record(self, job: str, inputs: Sequence[str], outputs: Sequence[str]) -> None:
        """Report one finished run. Lineage is extra detail, so a failure never stops the work."""
        if self.client is None or time.monotonic() < self._paused_until:
            return
        run = Run(runId=str(generate_new_uuid()))
        try:
            for state in (RunState.START, RunState.COMPLETE):
                self.client.emit(
                    RunEvent(
                        eventType=state,
                        eventTime=datetime.now(UTC).isoformat(),
                        run=run,
                        job=Job(namespace=NAMESPACE, name=job),
                        inputs=[InputDataset(namespace=NAMESPACE, name=n) for n in inputs],
                        outputs=[OutputDataset(namespace=NAMESPACE, name=n) for n in outputs],
                        producer="https://github.com/Adeeshalytics/Time-Capsule",
                    )
                )
        except Exception:
            self._paused_until = time.monotonic() + PAUSE_AFTER_FAILURE
            log.warning("could not report lineage for %s", job, exc_info=True)
