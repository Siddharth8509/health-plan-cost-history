# Change capture, the data generator and the history loader. No Spark, so it stays small.
FROM python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock /tmp/build/
RUN cd /tmp/build \
 && uv export --frozen --no-emit-project --only-group tools -o requirements.txt -q \
 && uv pip install --system --no-cache --require-hashes -r requirements.txt \
 && rm -rf /tmp/build \
 && useradd --uid 1000 --create-home app
COPY src /app/src
COPY tools /app/tools
COPY config /app/config
COPY docker/tools/capture_health.py /app/capture_health.py
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 TZ=UTC
WORKDIR /app
USER app
ENTRYPOINT ["python", "-m"]
# Which code this is. At the very end, so that a new commit doesn't build anything else again.
ARG CODE_VERSION=unknown
ENV CODE_VERSION=$CODE_VERSION
LABEL org.opencontainers.image.revision=$CODE_VERSION
