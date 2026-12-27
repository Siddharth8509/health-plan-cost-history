# dbt with the Trino adapter. Airflow starts one container per dbt run.
FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock /tmp/build/
RUN cd /tmp/build \
 && uv export --frozen --no-emit-project --only-group dbt -o requirements.txt -q \
 && uv pip install --system --no-cache --require-hashes -r requirements.txt \
 && rm -rf /tmp/build \
 && useradd --uid 1000 --create-home app \
 && mkdir -p /app/dbt && chown -R app /app
USER app
WORKDIR /app/dbt
COPY --chown=app dbt/packages.yml dbt/dbt_project.yml dbt/profiles.yml ./
ENV DBT_PROFILES_DIR=/app/dbt DBT_SEND_ANONYMOUS_USAGE_STATS=false PYTHONPATH=/app PYTHONUNBUFFERED=1
RUN dbt deps
COPY --chown=app dbt /app/dbt
COPY --chown=app src /app/src
ENTRYPOINT ["python", "-m", "src.utils.dbt_runner"]
# Which code this is. At the very end, so that a new commit doesn't build anything else again.
ARG CODE_VERSION=unknown
ENV CODE_VERSION=$CODE_VERSION
LABEL org.opencontainers.image.revision=$CODE_VERSION
