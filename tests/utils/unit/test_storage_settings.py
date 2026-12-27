"""With an own address and keys the platform works on MinIO. Without them it has to use S3 and the role of the machine,
and then nothing may be passed on: an empty key would win from the role."""

import pytest

from src.utils import object_store, settings, spark

MINIO = {
    "S3_ENDPOINT": "http://minio:9000", "AWS_ACCESS_KEY_ID": "me", "AWS_SECRET_ACCESS_KEY": "secret",
    "CATALOG_URI": "http://catalog:8181",
}  # fmt: skip


@pytest.fixture
def given(monkeypatch):
    """Sets exactly these settings, and returns what boto3 is called with."""

    def use(**values):
        for name in MINIO:
            monkeypatch.delenv(name, raising=False)
        for name, value in {"S3_REGION": "us-east-2", **values}.items():
            monkeypatch.setenv(name, value)
        asked = {}
        monkeypatch.setattr(object_store.boto3, "client", lambda service, **options: asked.update(options))
        object_store.client.cache_clear()
        object_store.client()
        object_store.client.cache_clear()
        return asked

    return use


def test_on_minio_everything_is_passed_on(given):
    boto = given(**MINIO)
    assert (boto["endpoint_url"], boto["aws_access_key_id"], boto["aws_secret_access_key"]) == (
        "http://minio:9000", "me", "secret",
    )  # fmt: skip
    assert boto["config"].s3 == {"addressing_style": "path"}
    options = spark.storage_options()
    assert options["spark.sql.catalog.lakehouse.uri"] == "http://catalog:8181"
    assert options["spark.sql.catalog.lakehouse.s3.endpoint"] == "http://minio:9000"
    assert options["spark.sql.catalog.lakehouse.s3.path-style-access"] == "true"
    assert options["spark.hadoop.fs.s3a.endpoint"] == "http://minio:9000"
    assert options["spark.hadoop.fs.s3a.path.style.access"] == "true"
    assert options["spark.hadoop.fs.s3a.access.key"] == "me"
    assert options["spark.hadoop.fs.s3a.secret.key"] == "secret"


@pytest.mark.parametrize("missing", [{}, dict.fromkeys(MINIO, "")], ids=["not set", "set to nothing"])
def test_on_s3_with_a_role_only_the_region_is_passed_on(given, missing):
    boto = given(**missing)
    assert set(boto) == {"region_name", "config"}
    assert boto["config"].s3 is None
    assert spark.storage_options() == {
        "spark.sql.catalog.lakehouse.client.region": "us-east-2",
        "spark.hadoop.fs.s3a.endpoint.region": "us-east-2",
    }


@pytest.mark.parametrize("only", ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"])
def test_half_a_pair_of_keys_is_a_mistake_and_not_a_role(given, only):
    with pytest.raises(RuntimeError, match="AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY"):
        given(**{only: "something"})


def test_the_secret_key_is_never_printed(given):
    given(**MINIO)
    assert "secret" not in repr(settings.storage()).replace("secret_key", "")
