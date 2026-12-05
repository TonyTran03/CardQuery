# CardQuery

Search Pokémon trading cards using plain language. CardQuery interprets the request, shows the search filters, and returns matching cards from a catalog of 517 cards.

**Repository:** [TonyTran03/CardQuery](https://github.com/TonyTran03/CardQuery)  
**Course:** INSY 684, McGill University

Example: `fire charizards with at least 150 hp`

## Run the project

Install Git and Docker Desktop with Linux containers enabled. Then run:

```bash
git clone https://github.com/TonyTran03/CardQuery.git
cd CardQuery
docker compose up --build -d
```

The first start trains and registers a model, so it can take several minutes. Internet access is needed for image builds and the first encoder download. Later starts reuse the saved model.

| Open in your browser | Address |
| --- | --- |
| CardQuery website | http://localhost:5000 |
| API documentation | http://localhost:8000/docs |
| MLflow experiments and models | http://localhost:5001 |
| Grafana dashboard | http://localhost:3000 |
| Prometheus metrics | http://localhost:9090 |

Grafana login: username `admin`; password from `GRAFANA_ADMIN_PASSWORD` (local default: `cardquery-local-demo`). Optional local settings belong in `.env`, based on `.env.example`.

Check startup or stop the project:

```bash
docker compose ps
docker compose logs -f mlflow api frontend drift-worker
docker compose down
```

`docker compose down` preserves saved data. Adding `-v` deletes the local data volumes and models.

## Website functions

These screenshots show the actual repository website running locally with the committed baseline model (`local-v1`). The full Docker setup loads the registered semantic model from MLflow.

### 1. Enter a search

Type a Pokémon name, type, HP requirement, rarity, or release year into the search box.

![CardQuery search page](docs/screenshots/home.png)

### 2. View matching cards and interpreted filters

Search for `fire charizards with at least 150 hp`. The page displays the interpreted filters, result count, matching cards, and model version. Card details include type, HP, rarity, set, and year.

![Search results and interpreted filters](docs/screenshots/search-results.png)

### 3. See when no cards match

A valid request can return no results. For example, `pikachu with at least 1000 hp` asks for cards outside the catalog's HP range.

![No matching cards message](docs/screenshots/no-results.png)

## Architecture

The application runs as seven Docker Compose services. The `mlflow` container also runs training, and the `frontend` container also runs the traffic simulator.

```mermaid
flowchart TB
    User["User in browser"] --> Web
    subgraph Frontend["frontend container"]
        Web["Flask search interface"]
        Sim["Normal and drift traffic simulator"]
    end
    subgraph Training["mlflow container"]
        Train["Prefect training workflow"] --> Registry["MLflow tracking and model registry"]
    end
    Examples["Labeled queries and frozen MiniLM encoder"] --> Train
    Registry --> Manifest["Pinned model manifest in shared volume"]
    subgraph Serving["api container"]
        API["FastAPI search and parser"]
        Metrics["HTTP metrics endpoint"]
        API --> Metrics
    end
    Manifest --> API
    Registry -->|Load registered model| API
    Catalog["Cleaned card catalog CSV"] --> API
    Web -->|Search requests| API
    API -->|Filters and matching cards| Web
    Sim -->|Unseen labeled queries| API
    API -->|Predictions| Sim
    subgraph Storage["postgres container"]
        Logs["prediction_logs"]
        Results["drift_runs and Evidently reports"]
    end
    Sim -->|Predictions and expected filters| Logs
    subgraph Monitoring["drift-worker container"]
        Worker["Evidently drift and performance evaluation"]
    end
    Logs --> Worker
    Ref["Frozen normal traffic reference"] --> Worker
    Worker --> Results
    subgraph Operations["Monitoring services"]
        Prom["prometheus container"]
        Graf["grafana container: dashboards and drift alert"]
    end
    Metrics -->|Scraped every 15 seconds| Prom
    Prom -->|HTTP metrics| Graf
    Results -->|Drift and model performance| Graf
```

Diagram source: [docs/architecture.mmd](docs/architecture.mmd).

| Component | What it does |
| --- | --- |
| Card catalog | Cleans and validates card metadata into a shared CSV. |
| ML parser | Combines frozen MiniLM features, TF-IDF/logistic regression, catalog name matching, and numeric rules to interpret queries. |
| Prefect and MLflow | Train candidates, track evaluation results, and register the selected model. |
| FastAPI | Loads the registered model and returns filters and matching cards. |
| Flask | Displays the search form, results, and user-facing messages. |
| Traffic simulator | Sends unseen normal/drift queries and stores predictions with expected labels. |
| PostgreSQL and Evidently | Store traffic, detect text-feature drift, and evaluate labeled predictions. |
| Prometheus and Grafana | Monitor API activity, display performance, and raise drift alerts. |
| GitHub Actions and GHCR | Run CI checks and publish container images after successful main-branch CI. |

### Service connections

Docker Compose supplies the internal connections automatically:

| Connection | Setting or address |
| --- | --- |
| Frontend/simulator to API | `API_BASE_URL=http://api:8000` |
| Training/API to MLflow | `MLFLOW_TRACKING_URI=http://mlflow:5000` |
| Simulator/worker to database | `DATABASE_URL`, pointing to `postgres:5432` |
| Prometheus to API metrics | `http://api:8000/metrics` |
| Grafana data sources | Prometheus and PostgreSQL |

The API loads the model version pinned in the shared `active_model.json` manifest. PostgreSQL stores `prediction_logs` and `drift_runs`. The simulator supplies labeled evaluation traffic; normal browser searches also contribute to HTTP metrics.

The original connection and integration guide is on page 14 of [CardQuery Team Assignments](CardQuery_Team_Assignments.pdf). The commands here follow the current Compose configuration, which combines training with MLflow and the simulator with the frontend.

## Team members and contributions


The table records the team's assigned component ownership. Shared integration work connects these components into the application.

| Team member | GitHub ID | Component | Contribution |
| --- | --- | --- | --- |
| Zoe Tsai | [Zoetsa](https://github.com/Zoetsa) | Data cleaning and card catalog | Normalize raw card metadata, validate fields and duplicate IDs, and prepare the shared card catalog CSV. |
| Alice Jia Ning Shi | [AliceJNShi](https://github.com/AliceJNShi) | ML model | Develop the query parser, prepare labeled examples, extract search filters, and evaluate model predictions. |
| Tony Tran | [TonyTran03](https://github.com/TonyTran03) | Backend API | Implement card filtering and FastAPI endpoints, connect the parser to search, and coordinate application integration. |
| Yasmine Mekki Berrada | [yasminebrrd](https://github.com/yasminebrrd) | Frontend and traffic simulator | Build the search interface and generate unseen normal/drift requests with expected labels for monitoring. |
| Amani-Myriam Maamar | [amani-1110](https://github.com/amani-1110) | Training pipeline and MLflow | Orchestrate training with Prefect, compare model candidates, track experiments, and register the selected model in MLflow. |
| Julia Al Rifai | [juliaalrifai](https://github.com/juliaalrifai) | Database and drift detection | Store prediction logs in PostgreSQL, evaluate drift and labeled performance with Evidently, and persist evaluation reports. |
| Lawrence Urielle Mboutchouang, Lawrence | [lawrence122](https://github.com/lawrence122) | Dashboards and alerts | Instrument API metrics, configure Prometheus, and build Grafana dashboards and drift alerts. |

## Try the drift demonstration

Wait for the initial normal simulator batch to finish. In `docker compose logs frontend`, look for `initial simulator run exited with code 0`.

Evaluate normal traffic:

```bash
docker compose exec drift-worker python -m monitoring.drift --reference data/reference_simulator.jsonl --once
```

Generate and evaluate drift traffic:

```bash
docker compose exec frontend python -m monitoring.simulator --mode drift --count 100
docker compose exec drift-worker python -m monitoring.drift --reference data/reference_simulator.jsonl --once
```

Open **CardQuery operations** in Grafana. Check request rate, errors, latency, drift share, exact match, and label coverage. The drift alert fires when drift share stays at or above 0.5 for 60 seconds, evaluated every 30 seconds. Drift measures changes in query length and token count; it does not by itself prove lower accuracy.

To return to normal traffic, repeat the simulator command with `--mode normal`, then run the evaluation command again. The background worker also checks new windows every 60 seconds.

## Retraining and tests

Train and activate a new model while the stack is running:

```bash
docker compose exec mlflow python -m api.bootstrap --retrain
docker compose restart api
```

For development, use Python 3.11+ in a virtual environment:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Evidently monitoring tests need a separate environment with `monitoring/requirements.txt`. See the component documentation for integration-test requirements.

## More documentation

- [Original team assignments and integration instructions](CardQuery_Team_Assignments.pdf)
- [Catalog and data source](catalog/README.md)
- [Semantic model and evaluation](parser/SEMANTIC.md)
- [Backend API](api/README.md)
- [Frontend and traffic simulator](frontend/README.md)
- [Training and MLflow](training/README.md)
- [Database and drift detection](monitoring/README.md)
- [Dashboards and alerts](api/observability.md)

This is a course demonstration with a bounded catalog and synthetic labeled queries. Pokémon card content belongs to its respective owners. See the catalog documentation for attribution and source details.
