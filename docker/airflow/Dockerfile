# Airflow only schedules. The work happens in the Spark, dbt and tools containers it starts.
FROM apache/airflow:3.3.1-python3.12 AS airflow
COPY src/__init__.py /opt/airflow/app/src/__init__.py
COPY src/utils /opt/airflow/app/src/utils
COPY src/dags /opt/airflow/app/src/dags
ENV PYTHONPATH=/opt/airflow/app AIRFLOW__CORE__DAGS_FOLDER=/opt/airflow/app/src/dags
# Which code this is. At the very end, so that a new commit doesn't build anything else again.
ARG CODE_VERSION=unknown
ENV CODE_VERSION=$CODE_VERSION
LABEL org.opencontainers.image.revision=$CODE_VERSION

# The same image with pytest, to check the DAGs without a running Airflow.
FROM apache/airflow:3.3.1-python3.12 AS test
RUN pip install --no-cache-dir pytest==9.2.0
ENV PYTHONPATH=/app AIRFLOW__CORE__DAGS_FOLDER=/app/src/dags AIRFLOW__CORE__LOAD_EXAMPLES=false \
    AIRFLOW__CORE__UNIT_TEST_MODE=true PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
ENTRYPOINT ["python", "-m", "pytest", "-p", "no:cacheprovider"]
