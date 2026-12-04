"""Part 7 tests: API instrumentation + provisioned Prometheus/Grafana configuration.

Offline by default. The last tests need the running stack and are opt-in:
    RUN_LOCAL_OBSERVABILITY_TESTS=1 python -m pytest tests/test_observability.py -q
"""
import json
import os
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from api.metrics import DURATION_BUCKETS, instrument_api

ROOT = Path(__file__).resolve().parents[1]
GRAFANA = ROOT / "api" / "grafana"


# --------------------------------------------------------------------------- helpers
def make_app() -> FastAPI:
    app = FastAPI()
    instrument_api(app)

    @app.post("/search")
    def search():
        return {"ok": True}

    @app.get("/cards/{card_id}")
    def card(card_id: str):
        return {"card_id": card_id}

    @app.get("/unavailable")
    def unavailable():
        raise HTTPException(status_code=503, detail="model_unavailable")

    @app.get("/crash")
    def crash():
        raise RuntimeError("unexpected")

    return app


@pytest.fixture()
def client() -> TestClient:
    # raise_server_exceptions=False so an unhandled error becomes a 500 response.
    return TestClient(make_app(), raise_server_exceptions=False)


def scrape(client: TestClient) -> dict:
    """GET /metrics -> {(sample_name, sorted label items): value}."""
    out = {}
    for family in text_string_to_metric_families(client.get("/metrics").text):
        for s in family.samples:
            out[(s.name, tuple(sorted(s.labels.items())))] = s.value
    return out


def value(samples: dict, name: str, **labels):
    return samples.get((name, tuple(sorted(labels.items()))))


# ------------------------------------------------------------- instrumentation tests
def test_metrics_endpoint_serves_prometheus_text(client):
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")


def test_counts_and_duration_recorded_after_requests(client):
    for _ in range(3):
        assert client.post("/search").status_code == 200
    s = scrape(client)
    labels = dict(method="POST", path="/search")
    assert value(s, "api_requests_total", status="200", **labels) == 3
    assert value(s, "api_request_duration_seconds_count", **labels) == 3
    assert value(s, "api_request_duration_seconds_sum", **labels) > 0
    assert value(s, "api_request_duration_seconds_bucket", le="+Inf", **labels) == 3


def test_metrics_route_is_not_counted(client):
    for _ in range(3):
        client.get("/metrics")
    client.post("/search")
    s = scrape(client)
    assert not [k for k in s if ("path", "/metrics") in k[1]]


def test_label_names_match_contract(client):
    client.post("/search")
    s = scrape(client)
    counter_labels = {k[1] for k in s if k[0] == "api_requests_total"}
    assert {frozenset(n for n, _ in ls) for ls in counter_labels} == {frozenset({"method", "path", "status"})}
    hist_labels = {frozenset(n for n, _ in k[1]) - {"le"} for k in s if k[0].startswith("api_request_duration_seconds")}
    assert hist_labels == {frozenset({"method", "path"})}


def test_route_template_is_used_instead_of_raw_path(client):
    client.get("/cards/a")
    client.get("/cards/b")
    s = scrape(client)
    assert value(s, "api_requests_total", method="GET", path="/cards/{card_id}", status="200") == 2
    assert not [k for k in s if ("path", "/cards/a") in k[1]]


def test_unknown_paths_are_labelled_unmatched(client):
    client.get("/nope-1")
    client.get("/nope-2")
    s = scrape(client)
    assert value(s, "api_requests_total", method="GET", path="unmatched", status="404") == 2


def test_server_errors_are_counted_as_5xx(client):
    client.get("/unavailable")
    client.get("/crash")  # unhandled exception -> 500
    s = scrape(client)
    assert value(s, "api_requests_total", method="GET", path="/unavailable", status="503") == 1
    assert value(s, "api_requests_total", method="GET", path="/crash", status="500") == 1


def test_histogram_buckets_match_contract(client):
    client.post("/search")
    s = scrape(client)
    les = {dict(k[1])["le"] for k in s if k[0] == "api_request_duration_seconds_bucket"}
    assert {float(x) for x in les} == {*DURATION_BUCKETS, float("inf")}
    assert tuple(DURATION_BUCKETS) == (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)


def test_apps_have_independent_registries():
    a, b = make_app(), make_app()  # would raise on duplicate metric registration
    ca, cb = TestClient(a), TestClient(b)
    ca.post("/search")
    assert value(scrape(ca), "api_requests_total", method="POST", path="/search", status="200") == 1
    assert value(scrape(cb), "api_requests_total", method="POST", path="/search", status="200") is None


def test_instrumenting_twice_is_rejected():
    app = FastAPI()
    instrument_api(app)
    with pytest.raises(RuntimeError):
        instrument_api(app)


# ------------------------------------------------------- provisioning / alert checks
def load_yaml(path: Path):
    return yaml.safe_load(path.read_text())


def test_alert_rule_matches_the_spec():
    group = load_yaml(GRAFANA / "provisioning/alerting/alert-rules.yml")["groups"][0]
    rule = group["rules"][0]
    assert group["interval"] == "30s"          # evaluate every 30 seconds
    assert rule["for"] in ("1m", "60s")        # pending for 60 seconds
    by_ref = {d["refId"]: d for d in rule["data"]}
    assert rule["condition"] in by_ref
    math = by_ref[rule["condition"]]["model"]
    assert math["type"] == "math" and ">= 0.5" in math["expression"]
    query = by_ref["A"]["model"]["rawSql"].lower()
    assert "drift_share" in query and "from drift_runs" in query
    assert "order by window_end desc" in query and "limit 1" in query


def test_alert_and_dashboard_use_provisioned_datasource_uids():
    sources = load_yaml(GRAFANA / "provisioning/datasources/datasources.yml")["datasources"]
    uids = {s["uid"] for s in sources}
    assert uids == {"cardquery-prometheus", "cardquery-postgres"}

    rule = load_yaml(GRAFANA / "provisioning/alerting/alert-rules.yml")["groups"][0]["rules"][0]
    used = {d["datasourceUid"] for d in rule["data"]} - {"__expr__"}
    assert used <= uids

    dash = json.loads((GRAFANA / "dashboards/cardquery-ops.json").read_text())
    for panel in dash["panels"]:
        if "datasource" not in panel:  # e.g. the alert list panel reads Grafana's own alert state
            assert panel["type"] == "alertlist"
            continue
        assert panel["datasource"]["uid"] in uids
        assert all(t["datasource"]["uid"] in uids for t in panel["targets"])


def test_dashboard_has_every_required_panel_and_threshold():
    dash = json.loads((GRAFANA / "dashboards/cardquery-ops.json").read_text())
    panels = {p["title"]: p for p in dash["panels"]}
    for title in ["Request rate", "5xx request rate", "p95 request duration",
                  "Latest drift share", "Exact match and label coverage"]:
        assert title in panels
    assert 'status=~"5.."' in panels["5xx request rate"]["targets"][0]["expr"]
    assert "histogram_quantile(0.95" in panels["p95 request duration"]["targets"][0]["expr"]
    sql = panels["Exact match and label coverage"]["targets"][0]["rawSql"]
    assert "exact_match" in sql and "label_coverage" in sql and "model_metrics" in sql
    steps = panels["Latest drift share"]["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert any(s["value"] == 0.5 for s in steps)


def test_dashboard_shows_status_codes_and_scrape_target_health():
    dash = json.loads((GRAFANA / "dashboards/cardquery-ops.json").read_text())
    panels = {p["title"]: p for p in dash["panels"]}
    assert "sum by (status)" in panels["Requests by status code"]["targets"][0]["expr"]
    assert 'up{job="cardquery-api"}' in panels["API scrape target"]["targets"][0]["expr"]
    assert len({p["id"] for p in dash["panels"]}) == len(dash["panels"])  # unique panel ids


def test_grafana_alert_is_linked_to_the_drift_panel_so_state_changes_are_recorded():
    rule = load_yaml(GRAFANA / "provisioning/alerting/alert-rules.yml")["groups"][0]["rules"][0]
    dash = json.loads((GRAFANA / "dashboards/cardquery-ops.json").read_text())
    panel = next(p for p in dash["panels"] if p["title"] == "Drift share over time")
    assert rule["annotations"]["__dashboardUid__"] == dash["uid"]
    assert rule["annotations"]["__panelId__"] == str(panel["id"])
    assert any(a.get("builtIn") and a["enable"] for a in dash["annotations"]["list"])
    assert any(p["type"] == "alertlist" for p in dash["panels"])
    assert any("ALERTS{" in t.get("expr", "") for p in dash["panels"] for t in p.get("targets", []))


def test_prometheus_loads_alert_rules_for_outage_and_5xx():
    config = load_yaml(ROOT / "api/prometheus.yml")
    assert config["rule_files"] == ["/etc/prometheus/alerts.yml"]
    rules = {r["alert"]: r for g in load_yaml(ROOT / "api/alerts.yml")["groups"] for r in g["rules"]}
    assert set(rules) == {"ApiDown", "ApiHighServerErrorRate"}
    assert 'up{job="cardquery-api"} == 0' in rules["ApiDown"]["expr"] and rules["ApiDown"]["for"] == "20s"
    assert 'status=~"5.."' in rules["ApiHighServerErrorRate"]["expr"]
    mounts = " ".join(COMPOSE["prometheus"]["volumes"])
    assert "/etc/prometheus/alerts.yml" in mounts


def test_prometheus_scrapes_the_api_metrics_endpoint():
    cfg = load_yaml(ROOT / "api/prometheus.yml")
    job = next(j for j in cfg["scrape_configs"] if j["job_name"] == "cardquery-api")
    assert job["metrics_path"] == "/metrics"
    assert job["static_configs"][0]["targets"] == ["api:8000"]


# ----------------------------------------------------------- container layout checks
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


def test_stack_is_the_minimal_container_set():
    # postgres/prometheus/grafana are stock images; api and frontend must be separate containers;
    # the drift worker needs Evidently's numpy 1.x runtime, so it cannot share an image with the
    # numpy 2.x API/MLflow stack. Everything else is folded into these seven.
    assert set(COMPOSE) == {"postgres", "mlflow", "api", "frontend", "drift-worker", "prometheus", "grafana"}


def test_mlflow_container_runs_training_bootstrap_and_gates_the_api():
    assert COMPOSE["mlflow"]["command"] == ["python", "-m", "training.serve"]
    assert "training" not in COMPOSE["api"]["depends_on"]
    assert COMPOSE["api"]["depends_on"]["mlflow"]["condition"] == "service_healthy"
    assert "active_model.json" in " ".join(COMPOSE["mlflow"]["healthcheck"]["test"])


def test_frontend_container_can_run_the_simulator():
    frontend = COMPOSE["frontend"]
    assert frontend["environment"]["DATABASE_URL"].startswith("postgresql://")
    assert frontend["environment"]["API_BASE_URL"] == "http://api:8000"
    assert frontend["depends_on"]["postgres"]["condition"] == "service_healthy"


def test_prometheus_and_grafana_mount_files_that_exist():
    for name in ("prometheus", "grafana"):
        for volume in COMPOSE[name]["volumes"]:
            source = volume.split(":")[0]
            if source.startswith("./"):
                assert (ROOT / source).exists(), source


def test_grafana_gets_the_database_settings_the_datasource_expands():
    env = COMPOSE["grafana"]["environment"]
    assert {"POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"} <= set(env)
    datasource = (GRAFANA / "provisioning/datasources/datasources.yml").read_text(encoding="utf-8")
    for name in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        assert "${" + name + "}" in datasource


# ----------------------------------------------------------- opt-in live-stack tests
LIVE = os.getenv("RUN_LOCAL_OBSERVABILITY_TESTS") == "1"
live = pytest.mark.skipif(not LIVE, reason="set RUN_LOCAL_OBSERVABILITY_TESTS=1 with the stack running")


@live
def test_live_prometheus_target_is_up():
    import httpx
    r = httpx.get(os.getenv("PROMETHEUS_URL", "http://localhost:9090") + "/api/v1/targets", timeout=10)
    jobs = {t["labels"]["job"]: t["health"] for t in r.json()["data"]["activeTargets"]}
    assert jobs.get("cardquery-api") == "up"


@live
def test_live_grafana_has_the_provisioned_alert_rule():
    import httpx
    auth = (os.getenv("GRAFANA_ADMIN_USER", "admin"), os.getenv("GRAFANA_ADMIN_PASSWORD", "cardquery-local-demo"))
    r = httpx.get(os.getenv("GRAFANA_URL", "http://localhost:3000") + "/api/v1/provisioning/alert-rules",
                  auth=auth, timeout=10)
    assert "cardquery-drift-share-high" in {x["uid"] for x in r.json()}
