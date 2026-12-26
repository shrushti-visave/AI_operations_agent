"""Optional OpenTelemetry tracing and metrics export for the FastAPI service."""

from __future__ import annotations

import os
from threading import Lock

from fastapi import FastAPI

_lock = Lock()
_configured = False


def instrument_fastapi(app: FastAPI) -> bool:
    """Instrument HTTP server spans/metrics when an OTLP endpoint is configured.

    Returns False when telemetry is intentionally disabled. The API remains
    usable without an exporter, which keeps tests and local library use simple.
    """
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return False

    global _configured
    with _lock:
        if not _configured:
            from opentelemetry import metrics, trace
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            resource = Resource.create({
                "service.name": os.environ.get("OTEL_SERVICE_NAME", "autonomous-ops-agent"),
                "deployment.environment.name": os.environ.get("OTEL_DEPLOYMENT_ENVIRONMENT", "local"),
            })
            insecure = endpoint.startswith("http://")
            tracer_provider = TracerProvider(resource=resource)
            tracer_provider.add_span_processor(BatchSpanProcessor(
                OTLPSpanExporter(endpoint=endpoint, insecure=insecure)
            ))
            trace.set_tracer_provider(tracer_provider)

            metric_reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint, insecure=insecure)
            )
            metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[metric_reader]))
            _configured = True

        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app)
    return True
