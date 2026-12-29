# Two images from one file:
#   api       review API, Inngest endpoint and database migrations (small)
#   pipeline  PDF ingestion, platform-run and Dagster (several GB: Docling, PyTorch)

FROM ghcr.io/astral-sh/uv:0.10.4 AS uv

FROM python:3.12-slim-bookworm AS base
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AGENTIC_DOCUMENT_ROOT=/data \
    AGENTIC_ENVIRONMENT=production
RUN useradd --uid 10001 --create-home app && install -d -o app -g app /data
WORKDIR /app

FROM python:3.12-slim-bookworm AS build-api
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-install-project --extra cloud --extra inngest --extra llm
COPY src src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --extra cloud --extra inngest --extra llm

FROM python:3.12-slim-bookworm AS build-pipeline
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-install-project --extra cloud --extra parsers --extra dagster --extra llm
COPY src src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --extra cloud --extra parsers --extra dagster --extra llm

FROM base AS pipeline
# Shared libraries that OpenCV loads at import time.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build-pipeline /app /app
COPY config config
COPY examples examples
ENV HF_HOME=/opt/models DAGSTER_HOME=/data/dagster
# Parse the sample with Docling so every model it needs is in the image. Otherwise the
# non-root user cannot store them, and ingestion silently falls back to PyMuPDF.
RUN python -c "from pathlib import Path; \
from pdf_ingestion.adapters.parsers.docling.parser import DoclingParser; \
DoclingParser().parse(Path('examples/sample_report.pdf'), document_id='build', checksum_sha256='0' * 64)" \
    && chmod -R a+rX /opt/models \
    && install -d -o app -g app /data/dagster
ENV HF_HUB_OFFLINE=1
USER app
VOLUME /data
CMD ["platform-run", "--output-dir", "/data"]

# Last stage, so a plain `docker build .` produces the API image.
FROM base AS api
COPY --from=build-api /app /app
USER app
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["uvicorn", "agentic_layer.api.server:app", "--host", "0.0.0.0", "--port", "8000"]
