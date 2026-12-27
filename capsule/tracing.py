"""Traces across the agent and the API. They carry IDs and outcomes, never customer data."""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import propagate, trace

_tracer = trace.get_tracer("capsule")


def start_exporting(service: str) -> None:
    """Send traces to OTEL_EXPORTER_OTLP_ENDPOINT, if it is set."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


@contextmanager
def span(
    name: str, headers: Mapping[str, str] | None = None, **attributes: str | int
) -> Iterator[None]:
    """Time a step. Given request headers, it joins the caller's trace."""
    parent = propagate.extract(dict(headers)) if headers is not None else None
    marked = {f"capsule.{key}": value for key, value in attributes.items()}
    with _tracer.start_as_current_span(name, context=parent, attributes=marked):
        yield


def trace_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    propagate.inject(headers)
    return headers
