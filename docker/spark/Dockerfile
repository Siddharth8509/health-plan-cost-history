# Spark with everything the jobs need. Two images are made of it: `job` with our code, and `dev` with the test tools.
FROM apache/spark:4.1.4-python3 AS base
USER root

# Iceberg, and what Spark needs to read files from S3-compatible storage. Each file is checked.
ENV MAVEN=https://repo1.maven.org/maven2
ADD --chmod=644 --checksum=sha256:d6ea6c5d099288daeb7d5a92061bd3d7d8f296492632b42378e5f2f0e3066242 \
    ${MAVEN}/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.11.0/iceberg-spark-runtime-4.1_2.13-1.11.0.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:d2d24e6b715b5656b9d238bf13b6682a07e2004dd36aad74a73aeb854319f4d9 \
    ${MAVEN}/org/apache/hadoop/hadoop-aws/3.4.2/hadoop-aws-3.4.2.jar /opt/spark/jars/
RUN cd /opt/spark/jars \
 && curl -fsSLO ${MAVEN}/software/amazon/awssdk/bundle/2.29.52/bundle-2.29.52.jar \
 && curl -fsSLO ${MAVEN}/software/amazon/s3/analyticsaccelerator/analyticsaccelerator-s3/1.2.1/analyticsaccelerator-s3-1.2.1.jar \
 && echo "b63eb928c2ac13bde07746bcfe7fb38bbdb4b5c5  bundle-2.29.52.jar" | sha1sum -c - \
 && echo "44f8cf72ed9d5f948de0ba29e437a17d723bb7bb  analyticsaccelerator-s3-1.2.1.jar" | sha1sum -c - \
 && chmod 644 bundle-2.29.52.jar analyticsaccelerator-s3-1.2.1.jar

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock /tmp/build/
RUN cd /tmp/build \
 && uv export --frozen --no-emit-project --only-group spark -o requirements.txt -q \
 && uv pip install --system --no-cache --require-hashes -r requirements.txt \
 && rm -rf /tmp/build

COPY docker/spark/spark-defaults.conf docker/spark/log4j2.properties /opt/spark/conf/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PATH=/opt/spark/bin:$PATH
WORKDIR /app

# Tests, formatting and type checks, with the same Python, Spark and packages as the real jobs. The code isn't in it:
# compose mounts the source folders.
FROM base AS dev
COPY pyproject.toml uv.lock /tmp/build/
RUN cd /tmp/build \
 && uv export --frozen --no-emit-project --only-group dev -o requirements.txt -q \
 && uv pip install --system --no-cache --require-hashes -r requirements.txt \
 && rm -rf /tmp/build
ENV PYTHONDONTWRITEBYTECODE=1 RUFF_NO_CACHE=true \
    PYTHONPATH=/app:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip
USER spark
ENTRYPOINT []

# One Spark job per container: Airflow starts it, it runs, it is removed.
FROM base AS job
COPY src /app/src
COPY config /app/config
USER spark
ENTRYPOINT ["/opt/spark/bin/spark-submit"]
# Which code this is. At the very end, so that a new commit doesn't build anything else again.
ARG CODE_VERSION=unknown
ENV CODE_VERSION=$CODE_VERSION
LABEL org.opencontainers.image.revision=$CODE_VERSION
