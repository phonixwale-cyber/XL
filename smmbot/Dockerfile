# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

RUN groupadd --system --gid 10001 bot && useradd --system --uid 10001 --gid bot --home /app bot

COPY --chown=bot:bot app ./app
COPY --chown=bot:bot scripts ./scripts
COPY --chown=bot:bot alembic.ini ./
COPY --chown=bot:bot docker/entrypoint.sh docker/healthcheck.py ./docker/
RUN mkdir -p /app/logs /app/data \
    && chown -R bot:bot /app/logs /app/data \
    && chmod +x /app/docker/entrypoint.sh

USER bot

HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=3 CMD ["python", "/app/docker/healthcheck.py"]

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["python", "-m", "app.main"]

# ---------------------------------------------------------------- test image
FROM base AS test
USER root
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY --chown=bot:bot tests ./tests
COPY --chown=bot:bot pyproject.toml ./
ENV RUFF_CACHE_DIR=/tmp/ruff-cache \
    MYPY_CACHE_DIR=/tmp/mypy-cache \
    COVERAGE_FILE=/tmp/.coverage \
    PYTEST_ADDOPTS="-p no:cacheprovider"
USER bot
ENTRYPOINT []
CMD ["pytest", "--cov=app"]
