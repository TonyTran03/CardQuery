"""Navigation links to the monitoring tools, as the *browser* reaches them.

The search page runs in a container, but the links are followed by the visitor's browser, so they
use public addresses (the published localhost ports), not Docker service names. Override with
GRAFANA_PUBLIC_URL / PROMETHEUS_PUBLIC_URL when the stack is hosted elsewhere; set one to an
empty string to hide its link. Anything that is not an http(s) URL is ignored.

The Prometheus link opens the graph page with a query already filled in, because Prometheus
draws nothing until a query has been run.
"""

from __future__ import annotations

import os
from urllib.parse import quote, urlencode

GRAFANA_DASHBOARD_PATH = "/d/cardquery-ops"
PROMETHEUS_EXPRESSION = "sum by (status) (rate(api_requests_total[1m]))"


def _base_url(env_name: str, default: str) -> str | None:
    raw = os.environ.get(env_name)
    value = default if raw is None else raw.strip()
    if not value.lower().startswith(("http://", "https://")):
        return None  # empty (disabled) or not a web URL
    return value.rstrip("/")


def monitoring_links() -> list[dict]:
    """Return [{"label", "href"}, ...] for the nav bar."""
    links = []
    grafana = _base_url("GRAFANA_PUBLIC_URL", "http://localhost:3000")
    if grafana:
        links.append({"label": "Grafana dashboard", "href": grafana + GRAFANA_DASHBOARD_PATH})
    prometheus = _base_url("PROMETHEUS_PUBLIC_URL", "http://localhost:9090")
    if prometheus:
        query = urlencode({"g0.expr": PROMETHEUS_EXPRESSION, "g0.tab": "0", "g0.range_input": "15m"},
                          quote_via=quote)
        links.append({"label": "Prometheus metrics", "href": f"{prometheus}/graph?{query}"})
    return links
