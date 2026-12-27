"""Reading and writing files in S3-compatible storage."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, BinaryIO

import boto3
from botocore.config import Config

from src.utils import settings


@dataclass(frozen=True)
class StoredFile:
    key: str
    etag: str
    size: int


@lru_cache(maxsize=1)
def client() -> Any:
    """What isn't set is left out, because boto3 then finds the address of S3 and the role of the machine itself."""
    s = settings.storage()
    options: dict[str, Any] = {"region_name": s.region}
    config = Config(retries={"max_attempts": 5, "mode": "standard"})
    if s.endpoint:
        options["endpoint_url"] = s.endpoint
        config = config.merge(
            Config(s3={"addressing_style": "path"})
        )  # there, a bucket has no address of its own
    if s.access_key:
        options |= {"aws_access_key_id": s.access_key, "aws_secret_access_key": s.secret_key}
    return boto3.client("s3", config=config, **options)


def list_files(prefix: str, bucket: str | None = None) -> list[StoredFile]:
    """All files under a prefix, sorted by name."""
    bucket = bucket or settings.storage().landing_bucket
    pages = client().get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    return [
        StoredFile(item["Key"], item["ETag"].strip('"'), item["Size"])
        for page in pages
        for item in page.get("Contents", [])
    ]


def spark_path(key: str = "") -> str:
    """Where Spark finds a landing file."""
    return f"s3a://{settings.storage().landing_bucket}/{key}"


def put(key: str, body: bytes | BinaryIO, bucket: str | None = None) -> None:
    client().put_object(Bucket=bucket or settings.storage().landing_bucket, Key=key, Body=body)


def get(key: str, bucket: str | None = None) -> bytes:
    return client().get_object(Bucket=bucket or settings.storage().landing_bucket, Key=key)["Body"].read()


def delete_prefix(prefix: str, bucket: str | None = None) -> int:
    bucket = bucket or settings.storage().landing_bucket
    files = list_files(prefix, bucket)
    for start in range(0, len(files), 1000):
        chunk = [{"Key": f.key} for f in files[start : start + 1000]]
        answer = client().delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
        # The request itself succeeds even when some of the files stay.
        if errors := answer.get("Errors"):
            raise RuntimeError(
                f"{len(errors)} files not deleted, first {errors[0]['Key']}: {errors[0]['Code']}"
            )
    return len(files)
