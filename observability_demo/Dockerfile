# Dummy API for the standalone Part 7 demo. Build context: the repository root.
FROM python:3.11-slim
WORKDIR /app
# Same pins as api/requirements.txt
RUN pip install --no-cache-dir fastapi==0.139.0 pydantic==2.14.4 uvicorn==0.34.2 prometheus-client==0.22.1
COPY api/metrics.py api/metrics.py
COPY observability_demo/dummy_api.py dummy_api.py
RUN touch api/__init__.py
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "dummy_api:app", "--host", "0.0.0.0", "--port", "8000"]
