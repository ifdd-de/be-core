"""Who asked for what, reported to an OpenTelemetry collector.

FastAPI records the requests and sends them (OTLP over HTTP). This module
switches that on with ``IFDD_BE_OTEL_ENABLED`` and adds what an audit needs:
the person and the client, every request, and no contents. Where the records
go is set by the standard variables, such as ``OTEL_EXPORTER_OTLP_ENDPOINT``.
"""

from __future__ import annotations

import os

from fastapi.telemetry import TelemetryConfig
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.propagators.textmap import TextMapPropagator
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from starlette.requests import HTTPConnection

from .logging import setup_logger

logger = setup_logger(__name__)

_ENDPOINTS = ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")


class _IgnoreHeaders(TextMapPropagator):
    """Takes nothing from the headers of a request and adds nothing to one.

    OpenTelemetry's own setting for this, ``OTEL_PROPAGATORS=none``, returns no
    context, and FastAPI (0.167) then answers every request with 500.
    """

    def extract(self, carrier, context=None, getter=None):
        """The context as it was."""
        return context if context is not None else otel_context.get_current()

    def inject(self, carrier, context=None, setter=None):
        """Nothing."""

    @property
    def fields(self):
        """No header."""
        return set()


class _WithoutQuery(SpanProcessor):
    """Replaces the query of the URL: it holds search words and other contents."""

    def on_start(self, span, parent_context=None):
        """Overwrite ``url.query`` before the span can be exported."""
        if "url.query" in (span.attributes or {}):
            span.set_attribute("url.query", "REDACTED")


def telemetry_config(enabled: bool) -> TelemetryConfig:
    """The ``telemetry`` argument of the FastAPI application.

    Args:
        enabled: ``IFDD_BE_OTEL_ENABLED``.

    Returns:
        One span per request if enabled, otherwise everything off, whatever
        the environment says. Metrics and logs stay off: the logs would carry
        the text of exceptions, and with it values of documents.
    """
    config: TelemetryConfig = {
        "tracing": enabled,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
        "auto_configure": enabled,
    }
    if not enabled:
        return config
    if not any(os.getenv(name) for name in _ENDPOINTS):
        logger.warning(f"IFDD_BE_OTEL_ENABLED is set, but not {_ENDPOINTS[0]}: nothing is sent")
    # The header "traceparent" of a request may say "not sampled" and names the
    # trace. A client must decide neither, so the header is not read (unless the
    # operator names propagators), and every request is recorded.
    if os.getenv("OTEL_PROPAGATORS", "none").strip().lower() in ("", "none"):
        propagate.set_global_textmap(_IgnoreHeaders())
    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(_WithoutQuery())
    config["tracer_provider"] = provider
    return config


def record_address(request: HTTPConnection) -> None:
    """Note where the request came from; also known if the token is refused."""
    if request.client:
        trace.get_current_span().set_attribute("client.address", request.client.host)


def record_caller(claims: dict) -> None:
    """Note the person (``sub``) and the client (``azp``) of a checked token.

    Identifiers only, no names. Without telemetry there is no span, and this
    does nothing.
    """
    span = trace.get_current_span()
    for attribute, claim in (("user.id", "sub"), ("ifdd.client", "azp")):
        if claims.get(claim):
            span.set_attribute(attribute, claims[claim])
