"""Prometheus instrumentation for the CardQuery API (Part 7).

It installs the request-metrics middleware AND the ``GET /metrics`` route.
Do not define ``/metrics`` anywhere else.

Metrics exposed
---------------
api_requests_total{method, path, status}           counter
api_request_duration_seconds{method, path}         histogram (_bucket/_sum/_count)

* ``path`` is the route template (``/cards/{card_id}``), never the raw URL, so
  label cardinality stays bounded. Requests that match no route use "unmatched".
* ``/metrics`` itself is never counted.
* Each call uses its own CollectorRegistry, so several apps (e.g. in tests)
  can be instrumented in one process without duplicate-registration errors.
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from fastapi.responses import Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI

METRICS_PATH = "/metrics"
UNMATCHED_PATH = "unmatched"
# prometheus_client appends the +Inf bucket automatically.
DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)


def _route_template(scope: dict) -> str:
    """Return the matched route's path template, or "unmatched".

    FastAPI stores the matched route in ``scope["route"]`` while routing; the
    middleware reads it after the request has been handled.
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    return template if template else UNMATCHED_PATH


class _MetricsMiddleware:
    """Pure-ASGI middleware (no BaseHTTPMiddleware) that records every request."""

    def __init__(self, app, requests_total: Counter, request_duration: Histogram):
        self.app = app
        self.requests_total = requests_total
        self.request_duration = request_duration

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == METRICS_PATH:
            await self.app(scope, receive, send)
            return

        # If the handler raises before a response starts, the server returns 500.
        status = 500
        started = time.perf_counter()

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            method = scope["method"]
            path = _route_template(scope)
            self.requests_total.labels(method, path, str(status)).inc()
            self.request_duration.labels(method, path).observe(elapsed)


def instrument_api(app: "FastAPI") -> None:
    """Install request metrics and the /metrics route on ``app`` (call once)."""
    if getattr(app.state, "metrics_registry", None) is not None:
        raise RuntimeError("instrument_api(app) was already called for this app")

    registry = CollectorRegistry()
    requests_total = Counter(
        "api_requests_total",
        "Total HTTP requests handled by the API.",
        ["method", "path", "status"],
        registry=registry,
    )
    request_duration = Histogram(
        "api_request_duration_seconds",
        "HTTP request duration in seconds.",
        ["method", "path"],
        buckets=DURATION_BUCKETS,
        registry=registry,
    )

    app.state.metrics_registry = registry
    app.add_middleware(
        _MetricsMiddleware,
        requests_total=requests_total,
        request_duration=request_duration,
    )

    def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    app.add_api_route(METRICS_PATH, metrics, methods=["GET"], include_in_schema=False)
