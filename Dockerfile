FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WEBHOOK_HOST=0.0.0.0 \
    STATE_DB_PATH=/app/data/state.db

WORKDIR /app

# Create non-root user (UID 1000 for Hugging Face Spaces compatibility) and persistent data directory
RUN useradd --create-home --uid 1000 --shell /bin/bash appuser && \
    mkdir -p /app/data && \
    chown -R appuser:appuser /app

COPY pyproject.toml requirements.txt README.md ./
COPY bls_monitor ./bls_monitor

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir . && \
    chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.getenv('WEBHOOK_PORT') or os.getenv('PORT') or '8080'; urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)" || exit 1

CMD ["python", "-m", "bls_monitor", "serve"]
