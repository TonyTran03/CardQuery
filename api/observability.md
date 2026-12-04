# Part 7: dashboards, metrics and alerts

Everything for Part 7 lives in `api/`: `metrics.py`, `prometheus.yml`, `grafana/`, this
file, and `tests/test_observability.py`. The services themselves are in the root
`docker-compose.yml` (`prometheus`, `grafana`).

## What it does

| Piece | Purpose |
| --- | --- |
| `instrument_api(app)` in `api/metrics.py` | Installs the request-metrics middleware **and** `GET /metrics`. `api/main.py` passes it to `create_app`. |
| Prometheus (`api/prometheus.yml`) | Scrapes `api:8000/metrics` every 15 s. |
| Grafana (`api/grafana/`) | Provisioned data sources, one dashboard, one alert rule, all from files. |

### Metrics

```
api_requests_total{method, path, status}                        counter
api_request_duration_seconds_{bucket,sum,count}{method, path}   histogram
```

Buckets: 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10 s (+Inf). `path` is
the route template (`/cards/{card_id}`) or `unmatched`, so label cardinality stays
bounded. `/metrics` itself is never counted. Unhandled exceptions count as status 500.

### Dashboard "CardQuery operations" (`uid: cardquery-ops`)

| Panel | Source |
| --- | --- |
| Request rate, 5xx request rate, p95 request duration | Prometheus |
| Latest drift share (red at >= 0.5), Drift share over time | PostgreSQL `drift_runs.drift_share` |
| Exact match and label coverage | PostgreSQL `drift_runs.model_metrics->>'exact_match'` and `->>'label_coverage'` |

### Alert "Data drift detected"

Fires when the latest `drift_runs.drift_share >= 0.5` for 60 seconds, evaluated every
30 seconds (group `cardquery-drift`, folder "CardQuery Alerts"). No external
notification is configured (optional in the assignment). View it under *Alerting ->
Alert rules*. No data counts as OK. The rule reads the newest row whatever its age, so if
the drift worker stops after a drifted run, the alert stays firing.

## Running it in the full stack

```powershell
docker compose up --build -d
```

Grafana: [localhost:3000](http://localhost:3000), user `admin`, password
`GRAFANA_ADMIN_PASSWORD`. Prometheus:
[localhost:9090](http://localhost:9090). To see the alert fire, follow the drift
demonstration in the root README; after the drift evaluation the dashboard's drift share
turns red and the alert is Firing within about 90 seconds.

`python scripts/smoke_stack.py --check-alert` automates this on a running stack.

## Container layout

The root stack runs seven containers. Prometheus, Grafana and PostgreSQL are stock images.
`mlflow` also runs the training bootstrap (`training/serve.py`); `frontend` also runs the
simulator (`frontend/entrypoint.py`). The API and frontend stay separate, and the drift worker stays separate because Evidently 0.4.40 needs
`numpy==1.26.4`/`pandas==2.2.3`.

## Tests

```powershell
python -m pytest tests/test_observability.py -q
```

Covers counts and histogram after requests, `/metrics` exclusion, label names, route
templates, `unmatched`, 5xx (503 and unhandled 500), bucket boundaries, independent
registries, the double-install guard, the alert/dashboard/data source/Prometheus
configuration (threshold 0.5, 30 s, 60 s), and the container layout. Two opt-in tests
need the live stack: `RUN_LOCAL_OBSERVABILITY_TESTS=1`.
