"""Navigation links to Grafana and Prometheus (no Flask needed)."""

from urllib.parse import parse_qs, urlparse

from frontend.links import PROMETHEUS_EXPRESSION, monitoring_links


def _links(monkeypatch, **env):
    for name in ("GRAFANA_PUBLIC_URL", "PROMETHEUS_PUBLIC_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return {link["label"]: link["href"] for link in monitoring_links()}


def test_defaults_point_at_the_published_local_ports(monkeypatch):
    links = _links(monkeypatch)
    assert links["Grafana dashboard"] == "http://localhost:3000/d/cardquery-ops"
    prometheus = urlparse(links["Prometheus metrics"])
    assert f"{prometheus.scheme}://{prometheus.netloc}{prometheus.path}" == "http://localhost:9090/graph"


def test_prometheus_link_opens_with_a_query_already_filled_in(monkeypatch):
    href = _links(monkeypatch)["Prometheus metrics"]
    params = parse_qs(urlparse(href).query)
    assert params["g0.expr"] == [PROMETHEUS_EXPRESSION]
    assert params["g0.tab"] == ["0"] and params["g0.range_input"] == ["15m"]
    assert "+" not in urlparse(href).query  # spaces encoded as %20


def test_public_urls_can_be_overridden_and_trailing_slashes_are_ignored(monkeypatch):
    links = _links(monkeypatch, GRAFANA_PUBLIC_URL="https://grafana.example.test/",
                   PROMETHEUS_PUBLIC_URL="https://prom.example.test//")
    assert links["Grafana dashboard"] == "https://grafana.example.test/d/cardquery-ops"
    assert links["Prometheus metrics"].startswith("https://prom.example.test/graph?")


def test_empty_value_hides_that_link(monkeypatch):
    assert list(_links(monkeypatch, GRAFANA_PUBLIC_URL="")) == ["Prometheus metrics"]
    assert list(_links(monkeypatch, PROMETHEUS_PUBLIC_URL="  ")) == ["Grafana dashboard"]
    assert _links(monkeypatch, GRAFANA_PUBLIC_URL="", PROMETHEUS_PUBLIC_URL="") == {}


def test_non_web_urls_are_ignored(monkeypatch):
    links = _links(monkeypatch, GRAFANA_PUBLIC_URL="javascript:alert(1)", PROMETHEUS_PUBLIC_URL="ftp://x.test")
    assert links == {}
