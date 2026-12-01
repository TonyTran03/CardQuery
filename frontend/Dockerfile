# Part 4 search page AND traffic simulator in one image. Build from the repo root:
#   docker build -f frontend/Dockerfile -t cardquery-frontend .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    API_BASE_URL=http://api:8000

WORKDIR /app
COPY frontend/requirements.txt frontend/requirements-simulator.txt frontend/
RUN pip install --no-cache-dir -r frontend/requirements.txt -r frontend/requirements-simulator.txt

COPY frontend/ frontend/
COPY shared/ shared/
# Simulator: Part 6 storage adapter, unseen labelled pools
COPY monitoring/ monitoring/
COPY data/unseen_normal.csv data/unseen_drift.csv data/
COPY tests/fixtures/unseen_normal.csv tests/fixtures/unseen_drift.csv tests/fixtures/

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=2).status != 200)"

CMD ["python", "-m", "frontend.entrypoint"]
