# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
# Tesseract for OCR of scanned pages. One OpenMP thread per OCR process; Celery gives us the parallelism.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
ENV OMP_THREAD_LIMIT=1
COPY requirements.txt .
RUN pip install -r requirements.txt

# Development image: test tooling included, code is bind-mounted by docker compose.
FROM base AS dev
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY . .
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]

# Production image: non-root, no test tooling.
FROM base AS prod
RUN useradd --system --uid 1001 --create-home traceipo \
    && mkdir -p /var/lib/traceipo/storage && chown -R traceipo /var/lib/traceipo
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini .
USER traceipo
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
