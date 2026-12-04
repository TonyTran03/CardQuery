from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import random
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
API_URL = os.environ.get("API_URL", "http://localhost:8000")
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://localhost:3000")
GRAFANA_AUTH = ("admin", os.environ.get("GRAFANA_ADMIN_PASSWORD", "cardquery-local-demo"))
POSTGRES_USER = os.environ.get("POSTGRES_USER", "cardquery")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "cardquery")

QUERY_POOL = ROOT / "data" / "unseen_normal.csv"
REFERENCE = "data/reference_simulator.jsonl"
MODEL_DOWN_OVERRIDE = ROOT / "scripts" / "compose.model-down.yml"
SCRAPE_SECONDS = 15
ALERT_NAME_FRAGMENT = "drift"
INVALID_KINDS = ("empty_query", "zero_limit", "unknown_field")


# --------------------------------------------------------------------------- output helpers
def say(message: str = "") -> None:
    print(message, flush=True)


def step(title: str) -> None:
    say(f"\n=== {title} ===")


# --------------------------------------------------------------------------- docker / http
def compose(*args: str, files: tuple[Path, ...] = (), capture: bool = False) -> str:
    """Run `docker compose ...` from the repository root."""
    command = ["docker", "compose"]
    for file in files:
        command += ["-f", str(file)]
    result = subprocess.run([*command, *args], cwd=ROOT, check=True, text=True, capture_output=capture)
    return result.stdout if capture else ""


def request_json(url: str, auth: tuple[str, str] | None = None, timeout: float = 10):
    request = Request(url)
    if auth:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def http_status(url: str, method: str = "GET", body: dict | None = None, timeout: float = 10) -> int:
    """Return the HTTP status code, or 0 when the server cannot be reached."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            response.read()
            return response.status
    except HTTPError as error:
        error.read()
        return error.code
    except (URLError, OSError):
        return 0


# --------------------------------------------------------------------------- traffic
def load_queries(path: Path = QUERY_POOL) -> list[str]:
    with open(path, newline="", encoding="utf-8") as handle:
        queries = [row["query"].strip() for row in csv.DictReader(handle) if row["query"].strip()]
    if not queries:
        raise SystemExit(f"No queries found in {path}")
    return queries


def build_request(rng: random.Random, queries: list[str], invalid_share: float) -> tuple[str, dict]:
    """One /search body: usually valid, sometimes invalid (the real API answers those with 422)."""
    query = rng.choice(queries)
    if rng.random() < invalid_share:
        kind = rng.choice(INVALID_KINDS)
        if kind == "empty_query":
            return kind, {"query": ""}
        if kind == "zero_limit":
            return kind, {"query": query, "limit": 0}
        return kind, {"query": query, "unexpected": True}
    return "valid", {"query": query, "limit": 20, "offset": 0}


def run_traffic(seconds: float, rps: float, invalid_share: float, seed: int = 42,
                api_url: str | None = None, queries: list[str] | None = None) -> Counter:
    """Send a steady stream of POST /search requests and return the status-code counts."""
    api_url = api_url or API_URL
    rng = random.Random(seed)
    queries = queries or load_queries()
    total = max(1, int(seconds * rps))
    interval = 1.0 / rps
    codes: Counter = Counter()
    started = time.monotonic()
    next_report = started + 10
    say(f"Sending {total} requests to {api_url}/search at about {rps:g}/s "
        f"({invalid_share:.0%} deliberately invalid)...")
    for index in range(total):
        delay = started + index * interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _kind, body = build_request(rng, queries, invalid_share)
        codes[http_status(f"{api_url}/search", "POST", body)] += 1
        if time.monotonic() >= next_report:
            say(f"  {index + 1}/{total} sent, status counts so far: {format_counts(codes)}")
            next_report += 10
    say(f"Done. Status counts: {format_counts(codes)}")
    if codes.get(0):
        say("  (status 0 means the API could not be reached)")
    return codes


def format_counts(codes: Counter) -> str:
    return ", ".join(f"{code}={count}" for code, count in sorted(codes.items())) or "none"


# --------------------------------------------------------------------------- stack queries
def prom_query(expression: str) -> list:
    url = f"{PROMETHEUS_URL}/api/v1/query?{urlencode({'query': expression})}"
    return request_json(url)["data"]["result"]


def prometheus_report(wait: bool = True) -> None:
    """Print what Prometheus actually holds, proving the API metrics arrived."""
    if wait:
        say(f"Waiting {SCRAPE_SECONDS + 5}s so Prometheus scrapes the API once more...")
        time.sleep(SCRAPE_SECONDS + 5)
    try:
        up = prom_query('max(up{job="cardquery-api"})')
        by_status = prom_query("sum by (status) (increase(api_requests_total[5m]))")
        p95 = prom_query("histogram_quantile(0.95, sum by (le) (rate(api_request_duration_seconds_bucket[5m])))")
    except (URLError, OSError, KeyError) as error:
        say(f"Prometheus not reachable at {PROMETHEUS_URL}: {error}")
        return
    say(f"Prometheus target cardquery-api: {'UP' if up and up[0]['value'][1] == '1' else 'DOWN or unknown'}")
    if by_status:
        counts = ", ".join(f"{row['metric'].get('status', '?')}={float(row['value'][1]):.0f}"
                           for row in sorted(by_status, key=lambda row: row["metric"].get("status", "")))
        say(f"Requests in the last 5 minutes by status: {counts}")
    else:
        say("Requests in the last 5 minutes: none recorded yet")
    if p95 and p95[0]["value"][1] not in ("NaN", "+Inf"):
        say(f"p95 request duration (5m): {float(p95[0]['value'][1]) * 1000:.0f} ms")
    print_prometheus_links()


def prometheus_ui_link(expression: str, minutes: int = 15) -> str:
    query = urlencode({"g0.expr": expression, "g0.tab": "0", "g0.range_input": f"{minutes}m"}, quote_via=quote)
    return f"{PROMETHEUS_URL}/graph?{query}"


def print_prometheus_links() -> None:
    """The Prometheus site draws nothing until a query runs, so print links that pre-fill one."""
    say("Open in Prometheus (its graph page is empty until a query runs; these links run one):")
    say(f"  requests by status : {prometheus_ui_link('sum by (status) (rate(api_requests_total[1m]))')}")
    say(f"  p95 latency        : "
        f"{prometheus_ui_link('histogram_quantile(0.95, sum by (le) (rate(api_request_duration_seconds_bucket[1m])))')}")
    say(f"  raw counter        : {prometheus_ui_link('api_requests_total')}")
    say(f"  scrape targets     : {PROMETHEUS_URL}/targets")


def latest_drift() -> dict | None:
    sql = ("SELECT window_end, drift_share, model_metrics->>'exact_match', model_metrics->>'label_coverage' "
           "FROM drift_runs ORDER BY window_end DESC LIMIT 1")
    output = compose("exec", "-T", "postgres", "psql", "-U", POSTGRES_USER, "-d", POSTGRES_DB,
                     "-tA", "-F", "|", "-c", sql, capture=True).strip()
    if not output:
        return None
    window_end, share, exact, coverage = output.split("|")
    return {"window_end": window_end, "drift_share": share, "exact_match": exact or "n/a",
            "label_coverage": coverage or "n/a"}


def alert_rule() -> dict | None:
    """The Grafana drift rule as Grafana reports it (state, health, lastError, alerts, ...)."""
    groups = request_json(f"{GRAFANA_URL}/api/prometheus/grafana/api/v1/rules", GRAFANA_AUTH)["data"]["groups"]
    for group in groups:
        for rule in group["rules"]:
            if ALERT_NAME_FRAGMENT in rule.get("name", "").lower():
                return rule
    return None


def alert_state() -> str | None:
    """Grafana state of the drift alert: inactive (normal), pending, or firing."""
    rule = alert_rule()
    return rule.get("state") if rule else None


def alert_history(limit: int = 20) -> list[dict]:
    """Alert state changes Grafana has recorded (the same data the dashboard annotations show)."""
    url = f"{GRAFANA_URL}/api/annotations?{urlencode({'type': 'alert', 'limit': limit})}"
    entries = []
    for row in request_json(url, GRAFANA_AUTH):
        when = datetime.fromtimestamp(row.get("time", 0) / 1000, timezone.utc).strftime("%H:%M:%S")
        entries.append({"time": when, "from": row.get("prevState") or "?", "to": row.get("newState") or "?",
                        "text": " ".join((row.get("text") or "").split())[:90]})
    return entries


def print_alert_history() -> None:
    try:
        history = alert_history()
    except (URLError, OSError, KeyError, ValueError) as error:
        say(f"Could not read Grafana alert history: {error}")
        return
    if not history:
        say("Grafana has recorded no alert state changes yet.")
        return
    say(f"Grafana alert history ({len(history)} state changes, newest first):")
    for entry in history[:8]:
        say(f"  {entry['time']}  {entry['from']} -> {entry['to']}  {entry['text']}")
    say("  (also drawn on the dashboard's 'Drift share over time' panel and the rule's History tab)")


def prom_alerts() -> list[tuple[str, str]]:
    """Alerts Prometheus currently holds, as (name, state) with state pending or firing."""
    rows = prom_query("ALERTS")
    return sorted({(row["metric"].get("alertname", "?"), row["metric"].get("alertstate", "?")) for row in rows})


def wait_for_prom_alert(name: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if (name, "firing") in prom_alerts():
                say(f"Prometheus alert {name} is FIRING ({PROMETHEUS_URL}/alerts)")
                return True
        except (URLError, OSError, KeyError):
            pass
        time.sleep(5)
    say(f"Prometheus alert {name} did not fire within {timeout:.0f}s; check {PROMETHEUS_URL}/alerts")
    return False


def diagnose_alert(drift_rows: list[dict], rule: dict | None, history: list[dict]) -> list[str]:
    """Plain-language findings about where the drift-alert chain stops. Pure, so it is testable."""
    findings = []
    shares = [float(row["drift_share"]) for row in drift_rows]
    if not drift_rows:
        findings.append("No drift_runs rows: the drift worker has not evaluated a window yet. "
                        "Run `python scripts/demo.py normal` first.")
    elif max(shares) < 0.5:
        findings.append("No recent drift run has drift_share >= 0.5, so there is nothing for the alert to fire on. "
                        "Run `python scripts/demo.py drift`.")
    if rule is None:
        findings.append("Grafana has no drift alert rule. Check api/grafana/provisioning/alerting and "
                        "`docker compose logs grafana`.")
    else:
        if rule.get("health") not in (None, "ok"):
            findings.append(f"The rule's health is '{rule.get('health')}': {rule.get('lastError') or 'no error text'}")
        if drift_rows and shares[0] >= 0.5 and rule.get("state") == "inactive":
            findings.append("The latest drift run is >= 0.5 but the rule is still Normal. Rules are evaluated every "
                            "30s and need 60s pending; wait about 90s, then check the rule's lastError.")
    if not history:
        findings.append("Grafana has recorded no alert state changes, so the alert has never left Normal.")
    if not findings:
        findings.append("The chain looks healthy: drift runs exist, the rule evaluates, and state changes are recorded.")
    return findings


def drift_history(limit: int = 5) -> list[dict]:
    sql = (f"SELECT window_end, drift_detected, drift_share FROM drift_runs "
           f"ORDER BY window_end DESC LIMIT {int(limit)}")
    output = compose("exec", "-T", "postgres", "psql", "-U", POSTGRES_USER, "-d", POSTGRES_DB,
                     "-tA", "-F", "|", "-c", sql, capture=True).strip()
    rows = []
    for line in output.splitlines():
        window_end, detected, share = line.split("|")
        rows.append({"window_end": window_end, "drift_detected": detected, "drift_share": share})
    return rows


def wait_for_alert(wanted: set[str], timeout: float = 240, interval: float = 10) -> str | None:
    deadline = time.monotonic() + timeout
    last = object()
    while time.monotonic() < deadline:
        try:
            state = alert_state()
        except (URLError, OSError, KeyError) as error:
            state = f"unreadable ({error})"
        if state != last:
            say(f"  alert state: {state}")
            last = state
        if state in wanted:
            return state
        time.sleep(interval)
    say(f"  gave up waiting for {sorted(wanted)} after {timeout:.0f}s; check Alerting -> Alert rules")
    return None


def wait_ready(expect_ready: bool, timeout: float = 120) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = http_status(f"{API_URL}/ready")
        if (status == 200) == expect_ready and status != 0:
            say(f"  API /ready -> {status}")
            return True
        time.sleep(3)
    say(f"  API did not become {'ready' if expect_ready else 'unavailable'} within {timeout:.0f}s")
    return False


def print_drift_row() -> None:
    row = latest_drift()
    if row is None:
        say("No drift_runs rows yet.")
        return
    say(f"Latest drift run: window_end={row['window_end']}  drift_share={row['drift_share']}  "
        f"exact_match={row['exact_match']}  label_coverage={row['label_coverage']}")


def simulate(mode: str, count: int) -> None:
    compose("exec", "-T", "frontend", "python", "-m", "monitoring.simulator", "--mode", mode, "--count", str(count))


def evaluate_drift() -> None:
    compose("exec", "-T", "drift-worker", "python", "-m", "monitoring.drift", "--reference", REFERENCE, "--once")


# --------------------------------------------------------------------------- scenarios
def scenario_status(_args) -> None:
    step("Stack status")
    compose("ps")
    say(f"API /ready -> {http_status(f'{API_URL}/ready')}")
    prometheus_report(wait=False)
    print_drift_row()
    try:
        say(f"Grafana drift alert: {alert_state()}")
    except (URLError, OSError, KeyError) as error:
        say(f"Grafana not reachable at {GRAFANA_URL}: {error}")
    try:
        say(f"Prometheus alerts: {prom_alerts() or 'none firing or pending'}")
    except (URLError, OSError, KeyError):
        pass
    say(f"\nDashboard: {GRAFANA_URL}/d/cardquery-ops  (user admin, password GRAFANA_ADMIN_PASSWORD)")


def scenario_traffic(args) -> None:
    step(f"Steady traffic for {args.seconds}s")
    say(f"Watch the dashboard: {GRAFANA_URL}/d/cardquery-ops  (Request rate, Requests by status code, p95)")
    run_traffic(args.seconds, args.rps, args.invalid_share, args.seed)
    prometheus_report()


def scenario_drift_mode(mode: str, args) -> None:
    title = {"normal": "Normal traffic: drift share stays low",
             "drift": "Drifted traffic: drift share rises and the alert fires",
             "recover": "Back to normal traffic: the alert clears"}[mode]
    step(title)
    simulate("drift" if mode == "drift" else "normal", args.count)
    evaluate_drift()
    print_drift_row()
    if not args.no_wait_alert:
        say("Waiting for Grafana (rule evaluates every 30s, fires after 60s pending)...")
        wait_for_alert({"firing"} if mode == "drift" else {"inactive"})
    print_alert_history()
    prometheus_report(wait=False)


def scenario_alert_check(_args) -> None:
    step("Alert check: where does the drift alert chain stop?")
    rows = drift_history()
    say("Latest drift runs (newest first):")
    for row in rows or []:
        say(f"  {row['window_end']}  drift_detected={row['drift_detected']}  drift_share={row['drift_share']}")
    if not rows:
        say("  none")
    try:
        rule = alert_rule()
    except (URLError, OSError, KeyError) as error:
        say(f"Grafana not reachable at {GRAFANA_URL}: {error}")
        rule = None
    if rule:
        say(f"Grafana rule: state={rule.get('state')} health={rule.get('health')} "
            f"lastEvaluation={rule.get('lastEvaluation')} lastError={rule.get('lastError') or '-'}")
        for alert in rule.get("alerts") or []:
            say(f"  instance: state={alert.get('state')} activeAt={alert.get('activeAt')} value={alert.get('value')}")
    print_alert_history()
    try:
        say(f"Prometheus alerts: {prom_alerts() or 'none firing or pending'}  ({PROMETHEUS_URL}/alerts)")
    except (URLError, OSError, KeyError) as error:
        say(f"Prometheus not reachable: {error}")
    try:
        history = alert_history()
    except (URLError, OSError, KeyError, ValueError):
        history = []
    say("\nFindings:")
    for finding in diagnose_alert(rows, rule, history):
        say(f"  - {finding}")


def scenario_model_down(args) -> None:
    step("Model outage: the API starts without a model")
    compose("-f", "docker-compose.yml", "-f", str(MODEL_DOWN_OVERRIDE.relative_to(ROOT)),
            "up", "-d", "--no-deps", "--force-recreate", "api")
    wait_ready(expect_ready=False, timeout=90)
    say("The search page at http://localhost:5000 now shows its 'model unavailable' message.")
    run_traffic(args.seconds, args.rps, 0.0)
    prometheus_report()
    wait_for_prom_alert("ApiHighServerErrorRate", timeout=60)
    say("Look at '5xx request rate' and 'Requests by status code' (503). Restore with: python scripts/demo.py model-up")


def scenario_model_up(_args) -> None:
    step("Restore the API with the registered model")
    compose("up", "-d", "--no-deps", "--force-recreate", "api")
    wait_ready(expect_ready=True, timeout=180)


def scenario_outage(args) -> None:
    step(f"API outage for {args.seconds}s")
    compose("stop", "api")
    say(f"API stopped. Prometheus marks the target DOWN within about {SCRAPE_SECONDS}s "
        f"('API scrape target' panel turns red) and the ApiDown alert fires after 20s more. "
        f"Waiting up to {args.seconds}s...")
    wait_for_prom_alert("ApiDown", timeout=args.seconds)
    compose("start", "api")
    wait_ready(expect_ready=True, timeout=180)
    prometheus_report()


def scenario_all(args) -> None:
    say(f"Open the dashboard now: {GRAFANA_URL}/d/cardquery-ops  (user admin)")
    scenario_status(args)
    scenario_traffic(argparse.Namespace(seconds=args.seconds, rps=5.0, invalid_share=0.1, seed=42))
    scenario_drift_mode("normal", argparse.Namespace(count=100, no_wait_alert=False))
    scenario_drift_mode("drift", argparse.Namespace(count=100, no_wait_alert=False))
    scenario_drift_mode("recover", argparse.Namespace(count=100, no_wait_alert=False))
    scenario_model_down(argparse.Namespace(seconds=60, rps=5.0))
    scenario_model_up(args)
    scenario_outage(argparse.Namespace(seconds=60))
    scenario_alert_check(args)
    scenario_status(args)


# --------------------------------------------------------------------------- CLI
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="scenario", required=True)

    sub.add_parser("status", help="show containers, Prometheus, latest drift run and alert state")

    traffic = sub.add_parser("traffic", help="steady valid + invalid traffic straight to the API")
    traffic.add_argument("--seconds", type=int, default=120)
    traffic.add_argument("--rps", type=float, default=5.0, help="requests per second (default 5)")
    traffic.add_argument("--invalid-share", type=float, default=0.1, help="share of invalid requests (422)")
    traffic.add_argument("--seed", type=int, default=42)

    for name, text in (("normal", "100 labelled normal requests + drift evaluation"),
                       ("drift", "100 labelled drift requests + evaluation; waits for the alert to fire"),
                       ("recover", "normal traffic again; waits for the alert to clear")):
        scenario = sub.add_parser(name, help=text)
        scenario.add_argument("--count", type=int, default=100)
        scenario.add_argument("--no-wait-alert", action="store_true", help="do not wait for Grafana")

    down = sub.add_parser("model-down", help="restart the API without a model (real 503s) and send traffic")
    down.add_argument("--seconds", type=int, default=60)
    down.add_argument("--rps", type=float, default=5.0)

    sub.add_parser("alert-check", help="show drift runs, the Grafana rule, alert history and Prometheus alerts")
    sub.add_parser("model-up", help="restart the API with the registered model")

    outage = sub.add_parser("outage", help="stop the API for a while, then start it again")
    outage.add_argument("--seconds", type=int, default=60)

    everything = sub.add_parser("all", help="the full story: traffic, normal, drift, recover, outages")
    everything.add_argument("--seconds", type=int, default=90, help="length of the warm-up traffic")
    return parser


def validate(args) -> None:
    if getattr(args, "rps", 1) <= 0:
        raise SystemExit("--rps must be greater than 0")
    if not 0 <= getattr(args, "invalid_share", 0) <= 1:
        raise SystemExit("--invalid-share must be between 0 and 1")
    if any(getattr(args, name, 1) < 1 for name in ("seconds", "count")):
        raise SystemExit("--seconds and --count must be at least 1")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    validate(args)
    handlers = {
        "status": scenario_status, "traffic": scenario_traffic, "model-down": scenario_model_down,
        "model-up": scenario_model_up, "outage": scenario_outage, "all": scenario_all,
        "alert-check": scenario_alert_check,
        "normal": lambda a: scenario_drift_mode("normal", a),
        "drift": lambda a: scenario_drift_mode("drift", a),
        "recover": lambda a: scenario_drift_mode("recover", a),
    }
    try:
        handlers[args.scenario](args)
    except subprocess.CalledProcessError as error:
        say(f"\nCommand failed: {' '.join(map(str, error.cmd))}\nIs the stack running? Try: docker compose ps")
        return 1
    except (URLError, OSError) as error:
        say(f"\nCould not reach a service: {error}\nIs the stack running? Try: docker compose ps")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
