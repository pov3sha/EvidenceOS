"""OpenTelemetry tracing setup for Evidence OS."""
from __future__ import annotations

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider


def configure_telemetry(service_name: str = "evidence-os-api", enabled: bool = True) -> trace.Tracer:
    if enabled:
        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        trace.set_tracer_provider(provider)
    return trace.get_tracer(service_name)

