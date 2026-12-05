# CardQuery architecture

CardQuery uses a registered query parser to turn plain-language requests into filters, then searches a validated Pokémon card catalog. The diagram shows how the project prepares its data offline and how Docker Compose trains, serves, and monitors the model.

```mermaid
flowchart TB
    subgraph ingestion["Data ingestion and preparation"]
        source["Pokémon TCG API"] -->|"Raw card records"| ingest["Normalize and validate records"]
        ingest --> catalog[("Cleaned card catalog CSV")]
        catalog -->|"Names and rarities for query generation"| examples[("Synthetic queries with labeled filters")]
    end

    subgraph training["Training and model management (MLflow container)"]
        encoder["Frozen MiniLM encoder"] --> train["Prefect: split data, train and select the parser"]
        train -->|"Parameters, metrics and artifacts"| tracking["MLflow Tracking"]
        train -->|"Register the selected pyfunc model"| registry["MLflow Model Registry"]
        registry -->|"Bootstrap records the version"| manifest[("Shared active_model.json")]
    end
    examples -->|"Labeled query CSV"| train

    subgraph serving["Frontend and model serving"]
        browser["User in browser"] -->|"Submit a plain-language query"| web["Flask frontend"]
        web -->|"POST /search"| api["FastAPI search endpoint"]
        api -->|"Normalized query"| model["Loaded parser: MiniLM, TF-IDF, classifiers and rules"]
        model -->|"Predicted filters"| search["Validate filters and search the card index"]
        search -->|"Filters, cards and count as JSON"| web
        web -->|"Render search results"| browser
    end
    manifest -->|"Pin model version at startup"| model
    registry -->|"Load model artifact at startup"| model
    catalog -->|"Load card index at startup"| search

    subgraph monitoring["Monitoring and evaluation"]
        simulator["Normal and drift traffic simulator"]
        logs[("PostgreSQL: prediction_logs")]
        reference[("Frozen normal-traffic reference")]
        worker["Evidently drift and performance worker"]
        reports[("PostgreSQL: drift_runs")]
        prometheus["Prometheus"]
        grafana["Grafana dashboards and drift alert"]

        simulator -->|"Save predictions and expected filters"| logs
        logs -->|"Labeled prediction windows"| worker
        reference -->|"Reference distribution"| worker
        worker -->|"Store drift and performance reports"| reports
        reports -->|"Evaluation metrics"| grafana
        prometheus -->|"Request rate, errors and latency"| grafana
    end
    simulator <-->|"POST /search and predicted filters"| api
    api -->|"Expose metrics for scraping at /metrics"| prometheus
```

The traffic simulator provides labeled examples for drift and prediction-quality checks. Grafana alerts on drift, and an operator can decide whether to retrain.
