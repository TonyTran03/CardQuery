"""Tests for scripts/demo.py using local fake HTTP servers (no Docker needed)."""
import importlib.util
import json
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("cardquery_demo", ROOT / "scripts" / "demo.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


class _Server:
    """Tiny HTTP server: `routes` maps (method, path) -> callable(body) -> (status, payload)."""

    def __init__(self, routes):
        outer = routes

        class Handler(BaseHTTPRequestHandler):
            def _serve(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or "null") if length else None
                handler = outer.get((method, self.path.split("?")[0]))
                status, payload = handler(body) if handler else (404, {})
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _fake_search(body):
    invalid = (not body.get("query")) or body.get("limit") == 0 or "unexpected" in body
    return (422, {"detail": "invalid"}) if invalid else (200, {"cards": []})


def test_query_pool_has_real_queries():
    queries = demo.load_queries()
    assert len(queries) >= 100 and all(q.strip() for q in queries)


def test_request_mix_is_deterministic_and_matches_the_share():
    queries = ["a", "b", "c"]
    rng_a, rng_b = random.Random(1), random.Random(1)
    run_a = [demo.build_request(rng_a, queries, 0.3) for _ in range(2000)]
    run_b = [demo.build_request(rng_b, queries, 0.3) for _ in range(2000)]
    assert run_a == run_b
    invalid = sum(kind != "valid" for kind, _ in run_a) / len(run_a)
    assert 0.25 < invalid < 0.35
    assert all(kind == "valid" for kind, _ in (demo.build_request(random.Random(2), queries, 0.0) for _ in range(50)))
    assert all(kind != "valid" for kind, _ in (demo.build_request(random.Random(3), queries, 1.0) for _ in range(50)))


def test_invalid_requests_violate_the_api_contract():
    rng = random.Random(5)
    for _ in range(200):
        kind, body = demo.build_request(rng, ["q"], 1.0)
        assert (not body.get("query")) or body.get("limit") == 0 or "unexpected" in body, (kind, body)


def test_traffic_hits_the_api_and_counts_status_codes():
    server = _Server({("POST", "/search"): _fake_search})
    try:
        codes = demo.run_traffic(seconds=1, rps=30, invalid_share=0.5, api_url=server.url, queries=["fire cards"])
    finally:
        server.close()
    assert sum(codes.values()) == 30 and set(codes) <= {200, 422}
    assert codes[200] > 0 and codes[422] > 0


def test_traffic_reports_status_zero_when_the_api_is_down():
    codes = demo.run_traffic(seconds=1, rps=5, invalid_share=0.0, api_url="http://127.0.0.1:9", queries=["q"])
    assert dict(codes) == {0: 5}


def test_alert_state_reads_the_drift_rule_from_grafana():
    payload = {"data": {"groups": [{"rules": [
        {"name": "Something else", "state": "inactive"},
        {"name": "Data drift detected (drift_share >= 0.5)", "state": "firing"}]}]}}
    server = _Server({("GET", "/api/prometheus/grafana/api/v1/rules"): lambda _b: (200, payload)})
    original = demo.GRAFANA_URL
    demo.GRAFANA_URL = server.url
    try:
        assert demo.alert_state() == "firing"
        assert demo.wait_for_alert({"firing"}, timeout=5, interval=0.1) == "firing"
    finally:
        demo.GRAFANA_URL = original
        server.close()


def test_prometheus_report_prints_target_counts_and_latency():
    results = {
        'max(up{job="cardquery-api"})': [{"metric": {}, "value": [0, "1"]}],
        "sum by (status) (increase(api_requests_total[5m]))": [
            {"metric": {"status": "200"}, "value": [0, "180.0"]},
            {"metric": {"status": "422"}, "value": [0, "20.0"]}],
        "histogram_quantile(0.95, sum by (le) (rate(api_request_duration_seconds_bucket[5m])))":
            [{"metric": {}, "value": [0, "0.045"]}],
    }
    printed = []
    original_url, original_prom, original_say = demo.PROMETHEUS_URL, demo.prom_query, demo.say
    demo.prom_query = lambda expression: results[expression]
    demo.say = printed.append
    try:
        demo.prometheus_report(wait=False)
    finally:
        demo.prom_query, demo.say, demo.PROMETHEUS_URL = original_prom, original_say, original_url
    text = "\n".join(printed)
    assert "UP" in text and "200=180" in text and "422=20" in text and "45 ms" in text


def test_prometheus_links_prefill_a_query_with_encoded_spaces():
    link = demo.prometheus_ui_link("sum by (status) (rate(api_requests_total[1m]))")
    assert link.startswith(demo.PROMETHEUS_URL + "/graph?g0.expr=")
    assert "+" not in link and "%20" in link and "g0.tab=0" in link and "g0.range_input=15m" in link
    printed = []
    original = demo.say
    demo.say = printed.append
    try:
        demo.print_prometheus_links()
    finally:
        demo.say = original
    text = "\n".join(printed)
    assert "requests by status" in text and "/targets" in text and "api_requests_total" in text


def _row(share, when="2026-12-01 10:00:00+00"):
    return {"window_end": when, "drift_detected": "t" if float(share) >= 0.5 else "f", "drift_share": str(share)}


def test_diagnose_reports_each_place_the_alert_chain_can_stop():
    healthy_rule = {"state": "firing", "health": "ok"}
    history = [{"time": "10:00:00", "from": "Normal", "to": "Alerting", "text": "x"}]
    assert "No drift_runs rows" in demo.diagnose_alert([], healthy_rule, history)[0]
    assert any("drift_share >= 0.5" in f for f in demo.diagnose_alert([_row(0.0)], healthy_rule, history))
    assert any("no drift alert rule" in f for f in demo.diagnose_alert([_row(1.0)], None, history))
    broken = {"state": "inactive", "health": "error", "lastError": "datasource unreachable"}
    findings = demo.diagnose_alert([_row(1.0)], broken, history)
    assert any("datasource unreachable" in f for f in findings)
    assert any("still Normal" in f for f in findings)
    assert any("never left Normal" in f for f in demo.diagnose_alert([_row(1.0)], healthy_rule, []))
    assert "looks healthy" in demo.diagnose_alert([_row(1.0)], healthy_rule, history)[0]


def test_alert_history_reads_grafana_state_changes():
    rows = [{"time": 1764583200000, "prevState": "Pending", "newState": "Alerting", "text": "drift   share\n1.0"},
            {"time": 1764583100000, "prevState": "Normal", "newState": "Pending", "text": ""}]
    server = _Server({("GET", "/api/annotations"): lambda _b: (200, rows)})
    original = demo.GRAFANA_URL
    demo.GRAFANA_URL = server.url
    try:
        history = demo.alert_history()
    finally:
        demo.GRAFANA_URL = original
        server.close()
    assert [(h["from"], h["to"]) for h in history] == [("Pending", "Alerting"), ("Normal", "Pending")]
    assert history[0]["text"] == "drift share 1.0" and len(history[0]["time"]) == 8


def test_prometheus_alerts_are_listed_and_waited_for():
    rows = [{"metric": {"alertname": "ApiDown", "alertstate": "firing"}, "value": [0, "1"]},
            {"metric": {"alertname": "ApiHighServerErrorRate", "alertstate": "pending"}, "value": [0, "1"]}]
    original_query, original_say = demo.prom_query, demo.say
    demo.prom_query = lambda expression: rows
    demo.say = lambda message="": None
    try:
        assert demo.prom_alerts() == [("ApiDown", "firing"), ("ApiHighServerErrorRate", "pending")]
        assert demo.wait_for_prom_alert("ApiDown", timeout=5) is True
        original_sleep = demo.time.sleep
        demo.time.sleep = lambda seconds: None
        try:
            assert demo.wait_for_prom_alert("ApiHighServerErrorRate", timeout=0.01) is False  # only pending
        finally:
            demo.time.sleep = original_sleep
    finally:
        demo.prom_query, demo.say = original_query, original_say


def test_cli_parses_every_scenario_and_rejects_bad_values():
    parser = demo.build_parser()
    for argv in (["status"], ["alert-check"], ["traffic", "--seconds", "5", "--rps", "2"], ["normal"], ["drift", "--count", "50"],
                 ["recover", "--no-wait-alert"], ["model-down"], ["model-up"], ["outage", "--seconds", "10"], ["all"]):
        assert parser.parse_args(argv).scenario == argv[0]
    for bad in (["traffic", "--rps", "0"], ["traffic", "--invalid-share", "2"], ["traffic", "--seconds", "0"]):
        try:
            demo.validate(parser.parse_args(bad))
        except SystemExit:
            continue
        raise AssertionError(f"{bad} should be rejected")


def test_model_down_override_only_breaks_the_manifest_path():
    override = yaml.safe_load((ROOT / "scripts" / "compose.model-down.yml").read_text(encoding="utf-8"))
    assert override == {"services": {"api": {"environment": {
        "CARDQUERY_ACTIVE_MODEL_PATH": "/app/active/missing_manifest.json"}}}}
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "CARDQUERY_ACTIVE_MODEL_PATH" in base["services"]["api"]["environment"]


def test_demo_targets_exist_in_the_stack():
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert {"frontend", "drift-worker", "postgres", "api"} <= set(services)
    assert (ROOT / demo.REFERENCE).exists() and demo.QUERY_POOL.exists()
