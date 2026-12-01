import argparse
import base64
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def compose(*args):
    subprocess.run(["docker", "compose", *args], check=True)


def get_json(url, auth=None):
    request = Request(url)
    if auth:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def wait_for(check, what, timeout=120, interval=5):
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except Exception as error:  # service still starting
            last = error
        time.sleep(interval)
    raise AssertionError(f"Timed out waiting for {what}: {last}")


def check_observability():
    """Prometheus scrapes the API; Grafana has the provisioned dashboard and alert rule."""
    def api_target_up():
        targets = get_json("http://localhost:9090/api/v1/targets")["data"]["activeTargets"]
        return any(t["labels"]["job"] == "cardquery-api" and t["health"] == "up" for t in targets)

    def counted_requests():
        result = get_json("http://localhost:9090/api/v1/query?" + urlencode({"query": "sum(api_requests_total)"}))
        rows = result["data"]["result"]
        return rows and float(rows[0]["value"][1]) > 0

    wait_for(api_target_up, "Prometheus to scrape the API")

    def alert_rules_loaded():
        groups = get_json("http://localhost:9090/api/v1/rules")["data"]["groups"]
        names = {rule["name"] for group in groups for rule in group["rules"]}
        return {"ApiDown", "ApiHighServerErrorRate"} <= names

    wait_for(alert_rules_loaded, "Prometheus to load the API alert rules")
    wait_for(counted_requests, "api_requests_total in Prometheus")
    auth = ("admin", os.environ.get("GRAFANA_ADMIN_PASSWORD", "cardquery-local-demo"))
    wait_for(lambda: get_json("http://localhost:3000/api/health").get("database") == "ok", "Grafana")
    dashboards = get_json("http://localhost:3000/api/search?" + urlencode({"query": "CardQuery"}), auth)
    assert any(d["uid"] == "cardquery-ops" for d in dashboards), dashboards
    rules = get_json("http://localhost:3000/api/v1/provisioning/alert-rules", auth)
    assert any(r["uid"] == "cardquery-drift-share-high" for r in rules), rules
    print("Observability: Prometheus target up, Grafana dashboard and drift alert rule provisioned.")


def wait_for_firing_alert():
    """Requires drift data (run after the drift loop); the rule needs 60 s pending."""
    auth = ("admin", os.environ.get("GRAFANA_ADMIN_PASSWORD", "cardquery-local-demo"))

    def firing():
        groups = get_json("http://localhost:3000/api/prometheus/grafana/api/v1/rules", auth)["data"]["groups"]
        return any(rule.get("state") == "firing" and "drift" in rule.get("name", "").lower()
                   for group in groups for rule in group["rules"])

    wait_for(firing, "the drift alert to fire", timeout=240, interval=10)
    print("Grafana drift alert is firing.")


def main(check_alert=False):
    query = "fire charizards with at least 150 hp"
    with urlopen("http://localhost:8000/ready", timeout=10) as response:
        assert response.status == 200
    request = Request("http://localhost:8000/search",
                      data=json.dumps({"query": query}).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=15) as response:
        result = json.load(response)
    assert result["filters"]["name"] == "Charizard" and result["total"] > 0
    assert result["model_version"].isdigit()
    invalid = Request("http://localhost:8000/parse",
                      data=json.dumps({"query": "under 0 hp"}).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        urlopen(invalid, timeout=15)
    except HTTPError as error:
        assert error.code == 422, error.read().decode()
    else:
        raise AssertionError("Contradictory numeric queries must return HTTP 422")
    with urlopen("http://localhost:5000/?" + urlencode({"q": query}), timeout=15) as response:
        assert "Charizard" in response.read().decode()
    with urlopen("http://localhost:8000/metrics", timeout=10) as response:
        assert "api_request_duration_seconds_bucket" in response.read().decode()
    cases = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/natural_queries.json").read_text(encoding="utf-8"))
    matched = 0
    for case in cases:
        request = Request("http://localhost:8000/parse", data=json.dumps({"query": case["query"]}).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=15) as response:
                matched += json.load(response)["filters"] == case["filters"]
        except HTTPError:
            pass
    assert matched / len(cases) >= 0.9, f"Natural-language regression: {matched}/{len(cases)}"
    print(f"Natural-language regression: {matched}/{len(cases)}")
    for mode in ("normal", "drift"):
        compose("exec", "-T", "frontend", "python", "-m", "monitoring.simulator",
                "--mode", mode, "--count", "100")
        compose("run", "--rm", "--no-deps", "drift-worker", "python", "-m", "monitoring.drift",
                "--reference", "data/reference_simulator.jsonl", "--once")
        check = f'''
import os
from monitoring.persistence import _connect
with _connect(os.environ['DATABASE_URL']) as conn:
    row = conn.execute('SELECT drift_detected, model_metrics, evidently_report FROM drift_runs ORDER BY window_end DESC LIMIT 1').fetchone()
    assert row is not None
    assert row[0] == {mode == 'drift'!r}, row
    assert row[1]['n_requests'] == 100 and row[1]['label_coverage'] == 1.0, row[1]
    assert row[2]['drift']['engine'] == row[2]['performance']['engine'] == 'evidently'
    print('Verified {mode}:', row[0], row[1])
'''
        compose("exec", "-T", "drift-worker", "python", "-c", check)
    check_observability()
    if check_alert:
        wait_for_firing_alert()
    print("Stack smoke test passed: registry, API, frontend, PostgreSQL, Evidently, drift, Prometheus, Grafana.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check-alert", action="store_true", help="also wait for the Grafana drift alert to fire")
    main(check_alert=cli.parse_args().check_alert)
