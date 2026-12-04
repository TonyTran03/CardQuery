# ONE image for every CardQuery process: api, frontend and ops differ only by command.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app
WORKDIR /app
COPY . /app

# Install each part's own dependency file if present, plus the integration layer's, in ONE pip run.
RUN set -eux; \
    args=""; \
    for f in parser/requirements-dev.txt training/requirements.txt monitoring/requirements.txt frontend/requirements.txt; do \
      if [ -f "$f" ]; then args="$args -r $f"; fi; \
    done; \
    pip install $args -r docker/requirements.txt; \
    chmod +x docker/ops-entrypoint.sh

# The API reads artifacts/active_model.json (agreed path). In Compose the file is written by `ops`
# onto the shared /state volume, so the agreed path is a symlink to it.
RUN mkdir -p /state artifacts && ln -sf /state/active_model.json artifacts/active_model.json

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
