"""Every address, name and password a job needs, read once from its environment.

Jobs never ask where they are running. Whoever starts them (Airflow, run.cmd, a test, or a cloud
scheduler later) passes the settings in, which is what keeps the same code usable on AWS.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# Where the employers are. A window "until 15 December" closes at midnight there, not at midnight UTC,
# which is 6 in the evening and the busiest hour. Moments are always stored in UTC; only days need this.
BUSINESS_TIME_ZONE = "America/Chicago"


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise RuntimeError(f"Setting {name} is missing. See .env.example and docker-compose.yml.")
    return value


@dataclass(frozen=True)
class Database:
    host: str
    port: int
    name: str
    user: str
    password: str = field(repr=False)

    def connect_args(self) -> dict[str, object]:
        return {
            "host": self.host,
            "port": self.port,
            "dbname": self.name,
            "user": self.user,
            "password": self.password,
            "connect_timeout": 10,
        }


def source_db(user: str = "capture") -> Database:
    password_setting = {
        "capture": "CAPTURE_DB_PASSWORD",
        "publisher": "PUBLISHER_DB_PASSWORD",
        "hr_admin": "SOURCE_DB_ADMIN_PASSWORD",
    }[user]
    return Database(
        host=_env("SOURCE_DB_HOST"),
        port=int(_env("SOURCE_DB_PORT", "5432")),
        name=_env("SOURCE_DB_NAME", "hr_app"),
        user=user,
        password=_env(password_setting),
    )


def ops_db() -> Database:
    return Database(
        host=_env("OPS_DB_HOST"),
        port=int(_env("OPS_DB_PORT", "5432")),
        name=_env("OPS_DB_NAME", "ops"),
        user="ops",
        password=_env("OPS_DB_PASSWORD"),
    )


def _optional(name: str) -> str | None:
    return os.environ.get(name) or None


@dataclass(frozen=True)
class Storage:
    """Without an endpoint it is AWS's own S3. Without keys, the role of the machine or container counts."""

    region: str
    landing_bucket: str
    endpoint: str | None
    access_key: str | None
    secret_key: str | None = field(repr=False)


def storage() -> Storage:
    found = Storage(
        region=_env("S3_REGION", "us-east-1"),
        landing_bucket=_env("LANDING_BUCKET", "landing"),
        endpoint=_optional("S3_ENDPOINT"),
        access_key=_optional("AWS_ACCESS_KEY_ID"),
        secret_key=_optional("AWS_SECRET_ACCESS_KEY"),
    )
    if bool(found.access_key) != bool(found.secret_key):
        raise RuntimeError(
            "Set both AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or none of them to use a role."
        )
    return found


def catalog_uri() -> str | None:
    """The address of the Iceberg REST catalog. Glue has none."""
    return _optional("CATALOG_URI")


def trino_connect_args() -> dict[str, object]:
    return {"host": _env("TRINO_HOST"), "port": int(_env("TRINO_PORT", "8080")), "user": "dbt"}


def pii_hash_key() -> bytes:
    return _env("PII_HASH_KEY").encode()


def airflow_run_id() -> str | None:
    return os.environ.get("AIRFLOW_RUN_ID")
