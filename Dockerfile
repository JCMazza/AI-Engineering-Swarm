# AI Software Factory — container image for the web UI + pipeline.
# Built for Cloud Run (honours $PORT) but runs anywhere:
#   docker build -t ai-swarm .
#   docker run -p 8000:8000 -e VERTEX_PROJECT=... ai-swarm
#
# Cloud Run:
#   gcloud run deploy ai-swarm --source . --region us-central1 \
#     --set-env-vars VERTEX_PROJECT=...,VERTEX_LOCATION=global
# (Vertex auth comes from the Cloud Run service account; no key files needed.)

FROM python:3.12-slim

# git is needed for --repo clone mode and PR publishing.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Optional extras (RAG, scanners, extra providers) — uncomment to bake them in:
# COPY requirements-optional.txt .
# RUN pip install --no-cache-dir -r requirements-optional.txt

COPY *.py ./
COPY static/ static/

# Non-root user; writable dirs for runtime state (projects, jobs.db, caches).
RUN useradd --create-home appuser \
    && mkdir -p projects .spec_cache .chroma \
    && chown -R appuser:appuser /app
USER appuser

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# $PORT is injected by Cloud Run; default to 8000 locally.
CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000}"]
