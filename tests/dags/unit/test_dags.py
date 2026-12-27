"""Checks every DAG without starting anything. Runs in the Airflow image: scripts/test.ps1 dags."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("airflow", reason="needs the Airflow image")

SECRETS = {
    "AWS_SECRET_ACCESS_KEY": "s3-secret", "CAPTURE_DB_PASSWORD": "capture-secret", "OPS_DB_PASSWORD": "ops-secret",
    "PUBLISHER_DB_PASSWORD": "publisher-secret", "PII_HASH_KEY": "hash-secret",
}  # fmt: skip
# Who gets which of them. Whoever adds a line here gives a job a key to somebody's data, so think twice.
EVERY_SPARK_JOB = {"AWS_SECRET_ACCESS_KEY", "OPS_DB_PASSWORD"}
MORE = {
    "src/quality/job_compare_source.py": {"CAPTURE_DB_PASSWORD", "PII_HASH_KEY"},
    "src/pipelines/recommendations/job_publish_recommendations.py": {"PUBLISHER_DB_PASSWORD"},
}
DBT = {"OPS_DB_PASSWORD"}
SOURCE = Path(__file__).parents[3]
DAG_IDS = {
    "dag_load_history", "dag_hr_history", "dag_plan_feed", "dag_recommendations", "dag_dbt_reports",
    "dag_data_quality", "dag_iceberg_maintenance",
}  # fmt: skip


@pytest.fixture(scope="module")
def dags():
    os.environ.update(SECRETS)
    os.environ.update(
        dict.fromkeys(
            ("S3_ENDPOINT", "CATALOG_URI", "SOURCE_DB_HOST", "OPS_DB_HOST", "TRINO_HOST", "TRINO_PORT"), "x"
        )
    )
    from airflow.dag_processing.dagbag import DagBag

    bag = DagBag(str(SOURCE / "src" / "dags"))
    assert bag.import_errors == {}
    return bag.dags


def containers(dag):
    return [t for t in dag.tasks if t.task_type == "DockerOperator"]


def order(dag):
    """Every task with everything that must have finished before it."""
    return {t.task_id: {u.task_id for u in t.get_flat_relatives(upstream=True)} for t in dag.tasks}


def test_all_dags_load_and_follow_the_house_rules(dags):
    assert set(dags) == DAG_IDS
    for dag in dags.values():
        assert dag.doc_md, f"{dag.dag_id} doesn't explain itself"
        assert dag.catchup is False, f"{dag.dag_id} would start hundreds of old runs"
        assert dag.max_active_runs == 1
        assert dag.dagrun_timeout is not None
        assert dag.has_on_failure_callback, f"nobody would hear that {dag.dag_id} failed"
        assert dag.has_on_success_callback


def test_people_read_words_and_not_technical_names(dags):
    labels = dict(
        re.findall(
            r"\('pipeline', '(\w+)',\s*'([^']+)'",
            (SOURCE / "docker/platform-db/sql/dashboards.sql").read_text(encoding="utf-8"),
        )
    )
    for dag in dags.values():
        assert dag.dag_display_name == labels[dag.dag_id.removeprefix("dag_")], (
            "Airflow and Grafana use other names"
        )
        for task in dag.tasks:
            assert " " in task.task_display_name, f"{dag.dag_id}.{task.task_id} has no name in words"


def test_every_container_is_limited_and_runs_an_existing_job(dags):
    for dag in dags.values():
        for task in containers(dag):
            assert task.pool == "spark", f"{task.task_id} could run next to another heavy job"
            assert task.mem_limit
            assert task.execution_timeout is not None
            assert task.auto_remove == "force"
            if "spark" in task.image:
                assert (SOURCE / task.command[0]).is_file(), f"{task.command[0]} doesn't exist"


def test_passwords_never_reach_the_airflow_screen(dags):
    for dag in dags.values():
        for task in containers(dag):
            shown = json.dumps([task.environment, task.command, task.labels], default=str)
            assert not [name for name, value in SECRETS.items() if value in shown]


def test_a_job_gets_only_the_passwords_it_needs(dags):
    seen = set()
    for dag in dags.values():
        for task in containers(dag):
            file = task.command[0]
            seen.add(file)
            allowed = DBT if "dbt" in task.image else EVERY_SPARK_JOB | MORE.get(file, set())
            assert SECRETS.keys() & task._private_environment.keys() == allowed, (
                f"{dag.dag_id}.{task.task_id}"
            )
    assert seen >= MORE.keys(), "a job in the list above doesn't exist any more"


def test_every_job_gets_the_settings_that_its_code_asks_for(dags):
    """The other direction: a job without its settings only fails at night."""
    needs = {
        "settings.pii_hash_key(": {"PII_HASH_KEY"},
        'settings.source_db("capture")': {"SOURCE_DB_HOST", "CAPTURE_DB_PASSWORD"},
        'settings.source_db("publisher")': {"SOURCE_DB_HOST", "PUBLISHER_DB_PASSWORD"},
        "settings.source_db(": {"SOURCE_DB_HOST"},
        "settings.trino_connect_args(": {"TRINO_HOST"},
    }
    for dag in dags.values():
        for task in containers(dag):
            spark = "spark" in task.image
            code = (SOURCE / (task.command[0] if spark else "src/utils/dbt_runner.py")).read_text(
                encoding="utf-8"
            )
            wanted = {"OPS_DB_HOST"} | ({"S3_ENDPOINT", "CATALOG_URI"} if spark else {"TRINO_PORT"})
            wanted = wanted.union(*(names for words, names in needs.items() if words in code))
            assert wanted <= task._private_environment.keys(), f"{dag.dag_id}.{task.task_id}"


def test_scheduled_dags_wait_until_the_history_is_loaded(dags):
    for dag_id in DAG_IDS - {"dag_load_history"}:
        first = [t.task_id for t in dags[dag_id].tasks if not t.upstream_task_ids]
        assert first == ["history_is_loaded"], dag_id


def test_hr_gold_is_only_built_on_a_checked_history(dags):
    before = order(dags["dag_hr_history"])
    assert {"bronze_hr", "silver_hr_scd2", "check_scd2"} <= before["gold_hr"]
    assert "gold_hr" in before["announce"]


def test_nothing_in_gold_changes_before_the_delivery_passed_its_check(dags):
    """In the nightly DAG and in every delivery of the first load."""
    gold = ("gold_expected_oop", "gold_plan_catalogue")
    nightly = order(dags["dag_plan_feed"])
    assert all("check_plan_counts" in nightly[step] for step in (*gold, "announce"))
    assert all(
        step in nightly["check_plan_counts"]
        for step in ("silver_plans", "silver_benefit_design", "silver_plan_pricing")
    )
    replay = order(dags["dag_load_history"])
    boxes = {task.split(".")[0] for task in replay if task.startswith("vendor_")}
    assert len(boxes) == 3
    for box in boxes:
        assert all(f"{box}.check_plan_counts" in replay[f"{box}.{step}"] for step in gold)


def test_no_plan_is_on_sale_before_its_cost_is_known(dags):
    assert "gold_expected_oop" in order(dags["dag_plan_feed"])["gold_plan_catalogue"]


def test_the_recommendations_never_touch_the_vendors_files_or_the_cleaned_tables(dags):
    """So an HR change is ranked with the last good catalogue, also while a delivery is refused."""
    commands = [t.command[0] for t in containers(dags["dag_recommendations"])]
    assert commands == [
        "src/pipelines/recommendations/job_gold_plan_recommendations.py",
        "src/pipelines/recommendations/job_publish_recommendations.py",
    ]
    for file in commands:
        assert "silver" not in (SOURCE / file).read_text(encoding="utf-8")


def test_the_recommendations_follow_the_data_and_the_calendar(dags):
    """A window closes at midnight, also when nobody changed anything that day."""
    recommendations = dags["dag_recommendations"]
    assert {a.name for _, a in recommendations.timetable.asset_condition.iter_assets()} == {
        "lakehouse/gold/hr",
        "lakehouse/gold/plans",
    }
    assert "15 6 * * *" in str(recommendations.timetable.timetable.serialize())
    assert recommendations.get_task("announce").trigger_rule == "all_success"


def test_the_reports_follow_the_recommendations_and_the_calendar(dags):
    """Who is covered today changes at midnight, also when the recommendations failed and called nobody."""
    timetable = dags["dag_dbt_reports"].timetable
    assert {a.name for _, a in timetable.asset_condition.iter_assets()} == {
        "lakehouse/gold/plan_recommendations"
    }
    assert "45 6 * * *" in str(timetable.timetable.serialize())


def test_no_report_is_built_on_a_broken_history(dags):
    """Neither freshness nor dbt's own tests would notice a gap in silver."""
    reports = dags["dag_dbt_reports"]
    assert reports.get_task("stop_if_check_failed").op_args == ("scd2_valid",)
    before = order(reports)
    assert before["build"] == {"history_is_loaded", "stop_if_check_failed", "freshness"}
    assert "stop_if_check_failed" in before["freshness"]


def test_checks_are_not_retried(dags):
    for dag in dags.values():
        for task in containers(dag):
            if "check" in task.task_id or "compare" in task.task_id or task.task_id == "build":
                assert task.retries == 0, f"{task.task_id}: trying again only hides a problem"


@pytest.mark.parametrize(
    ("code", "second_try"),
    [(65, False), (1, True), (137, True)],
    ids=["refused the data", "failed", "too little memory"],
)
def test_a_job_that_refused_the_data_is_not_tried_again(dags, code, second_try):
    """A delivery that is refused, for example. It would be refused three times, and the message would come late."""
    from airflow.sdk.definitions.retry_policy import RetryAction

    from src.utils.refusal import EXIT_CODE

    assert EXIT_CODE == 65
    for dag in dags.values():
        for task in containers(dag):
            assert task.retry_policy is not None, f"{dag.dag_id}.{task.task_id}"
    task = dags["dag_plan_feed"].get_task("bronze_plan_feed")
    assert task.retries == 2, "a storage that doesn't answer deserves another try"
    ended = with_answer(task, {"StatusCode": code})
    decision = task.retry_policy.evaluate(ended, 1, task.retries)
    assert (decision.action != RetryAction.FAIL) == second_try


def with_answer(task, answer):
    """The error of Airflow's own operator when Docker answers this at the end of a container."""
    from copy import copy

    from airflow.providers.docker.exceptions import DockerContainerFailedException

    task = copy(task)
    task.__dict__["hook"] = SimpleNamespace(
        api_client=SimpleNamespace(
            create_host_config=lambda **_: None,
            create_container=lambda **_: {"Id": "x"},
            attach=lambda **_: iter(()),
            start=lambda _: None,
            wait=lambda _: answer,
            remove_container=lambda *_, **__: None,
        )
    )
    with pytest.raises(DockerContainerFailedException) as ended:
        task._run_image_with_mounts([], add_tmp_variable=False)
    return ended.value


def test_whoever_can_refuse_ends_with_the_number_that_airflow_looks_for(dags):
    for dag in dags.values():
        for task in containers(dag):
            if task.image == "benefits-lakehouse/spark:local":
                code = (SOURCE / task.command[0]).read_text(encoding="utf-8")
                assert "start(main)" in code, (
                    f"{task.command[0]}: what it calls can refuse, too (merge.py, spark.py)"
                )


def test_a_job_may_not_take_longer_than_its_dag(dags):
    for dag in dags.values():
        for task in containers(dag):
            assert task.execution_timeout < dag.dagrun_timeout, f"{dag.dag_id}.{task.task_id}"
    weekly = dags["dag_iceberg_maintenance"]
    assert weekly.get_task("maintain_tables").execution_timeout > weekly.dagrun_timeout / 2, (
        "one step takes care of every table"
    )


def test_history_is_replayed_in_the_order_it_happened(dags):
    before = order(dags["dag_load_history"])
    steps = [
        "files_are_in_place", "vendor_october_2025.gold_plan_catalogue", "snapshot_october_2025", "hr_until_may_2026.gold_hr",
        "recommend_may_2026.gold_plan_recommendations", "vendor_june_2026.gold_plan_catalogue", "snapshot_june_2026",
        "recommend_june_2026.gold_plan_recommendations",
        "hr_until_october_2026.gold_hr", "recommend_october_2026.gold_plan_recommendations",
        "vendor_october_2026.gold_plan_catalogue", "snapshot_october_2026", "hr_until_today.gold_hr",
        "recommend_today.publish_recommendations", "switch_on_scheduled_dags",
    ]  # fmt: skip
    for earlier, later in pairwise(steps):
        assert earlier in before[later], f"{later} doesn't wait for {earlier}"


def test_lists_after_the_correction_of_june_are_made_that_day(dags):
    """Who chose in July must not get a list with plans that were withdrawn on 1 June."""
    task = dags["dag_load_history"].get_task("recommend_june_2026.gold_plan_recommendations")
    assert task.command[1:] == ["--as-of", "2026-06-01"]


@pytest.mark.parametrize(
    ("state", "message"),
    [({"source_loaded": "x", "history_loaded": "y"}, "already loaded"), ({}, "prepares the files first"), ({"source_loaded": "x"}, None)],
    ids=["a second time", "without files", "the first time"],
)  # fmt: skip
def test_the_first_load_works_once(dags, monkeypatch, state, message):
    from src.utils import run_log

    monkeypatch.setattr(run_log, "get_state", state.get)
    start = dags["dag_load_history"].get_task("files_are_in_place").python_callable
    if message is None:
        start()
        return
    with pytest.raises(RuntimeError, match=message):
        start()


@pytest.mark.parametrize(
    ("results", "message"),
    [
        ([("employee", True), ("employer", True)], None),
        ([("employee", True), ("employer", False)], r"failed for employer \(2026-12-01 08:00 UTC\)"),
        ([], "no result of a check called scd2_valid"),
    ],
    ids=["all passed", "one failed", "never ran"],
)
def test_a_dag_can_refuse_to_build_on_wrong_data(dags, monkeypatch, results, message):
    from airflow.sdk.exceptions import AirflowFailException

    from src.dags.helpers.steps import stop_if_check_failed
    from src.utils import postgres, settings

    monkeypatch.setattr(settings, "ops_db", lambda: None)
    moment = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    monkeypatch.setattr(postgres, "query", lambda _db, _sql, _name: [(*r, moment) for r in results])
    if message is None:
        stop_if_check_failed.function("scd2_valid")
        return
    with pytest.raises(AirflowFailException, match=message):
        stop_if_check_failed.function("scd2_valid")


@pytest.mark.parametrize(
    ("results", "changed"),
    [
        (['{"changed": 0}', '{"changed": 0}'], 0),
        (['{"changed": 3, "files": 1}', '{"changed": 4}'], 7),
        (['{"changed": 0}', "something unreadable"], 1),
        ([None], 1),
    ],
)
def test_changed_rows_are_added_up(results, changed):
    from src.dags.helpers.jobs import rows_changed

    assert rows_changed(results) == changed


@pytest.fixture
def announcing(dags, monkeypatch):
    """Runs the task that tells other DAGs. Gives what it noted, or None when it was skipped."""
    from airflow.sdk.exceptions import AirflowSkipException

    from src.utils import run_log

    def run(dag_id, reported, news, attempt=1):
        asked, noted = [], []
        monkeypatch.setattr(run_log, "unannounced", lambda pipeline: (asked.append(pipeline), news)[1])
        monkeypatch.setattr(
            run_log, "note_announced", lambda pipeline, marks: noted.append((pipeline, marks))
        )
        tell = dags[dag_id].get_task("announce").python_callable
        try:
            tell(reported, ti=SimpleNamespace(try_number=attempt))
        except AirflowSkipException:
            return None
        finally:
            assert asked == [{"dag_hr_history": "hr_history", "dag_plan_feed": "plan_feed"}[dag_id]]
        return noted

    return run


@pytest.mark.parametrize("dag_id", ["dag_hr_history", "dag_plan_feed"])
def test_a_change_is_announced_also_when_the_attempt_that_made_it_failed_afterwards(announcing, dag_id):
    """The second attempt finds nothing left to do and reports 0. What gold has written down tells the truth."""
    pipeline = dag_id.removeprefix("dag_")
    assert announcing(dag_id, ['{"changed": 0}'], {"employee": 7}) == [(pipeline, {"employee": 7})]


def test_no_news_is_not_announced(announcing):
    assert announcing("dag_hr_history", ['{"changed": 0}'], {}) is None


def test_a_second_attempt_to_announce_always_does(announcing):
    """The first may have noted the news as told, and failed before Airflow heard about it."""
    assert announcing("dag_hr_history", ['{"changed": 0}'], {}, attempt=2) == [("hr_history", {})]


def test_an_announcement_that_fails_is_tried_again(dags):
    assert dags["dag_hr_history"].get_task("announce").retries >= 2


def test_the_whole_history_is_checked_every_day(dags):
    """Every hour only the tables with new changes are checked. Damage done by hand would stay unseen."""
    check = dags["dag_data_quality"].get_task("check_scd2")
    assert check.command == ["src/quality/job_check_scd2.py", "--all"]
    assert check.upstream_task_ids == {"refresh_hr_gold"}


# ---------------------------------------------------------------------- after a crash of the scheduler
class PretendedDocker:
    """Finds containers by label and network, like the real one. Removing one can go wrong."""

    def __init__(self, *known, answer=None):
        self.known, self.answer, self.removed = known, answer, []

    def containers(self, all, filters):
        return [
            c
            for c in self.known
            if filters["label"] in c["Labels"]
            and c["network"] == filters["network"]
            and (all or c["Status"].startswith("Up"))
        ]

    def remove_container(self, container, force):
        from docker.errors import APIError

        assert force, "without it, Docker refuses to remove a container that is running"
        self.removed.append(container)
        if self.answer:
            raise APIError("no", response=SimpleNamespace(status_code=self.answer, url="", reason=""))


def lost(name, status="Up 3 minutes", network="benefits-lakehouse", label="benefits-lakehouse.job"):
    return {"Id": name, "Labels": {label: name}, "Status": status, "network": network}


@pytest.fixture
def before_a_job(dags, monkeypatch):
    """Does what happens before a job's container starts. Gives the rows of the run log that were closed."""
    from src.utils import run_log

    task = dags["dag_hr_history"].get_task("gold_hr")

    def run(docker):
        closed = []
        monkeypatch.setattr(type(task), "cli", docker)
        monkeypatch.setattr(run_log, "close_abandoned", lambda: closed.append(list(docker.removed)))
        task._pre_execute_hook({"task": task})
        return closed

    return run


def test_every_job_first_looks_for_one_that_airflow_lost(dags):
    from src.dags.helpers.jobs import stop_lost_jobs

    for dag in dags.values():
        for task in containers(dag):
            assert task._pre_execute_hook is stop_lost_jobs, f"{task.task_id} could run next to a lost job"


def test_a_lost_job_is_removed_and_the_log_says_so(before_a_job, caplog):
    """Also one that has ended: nobody else would ever remove it. The run log is closed when none is left."""
    docker = PretendedDocker(lost("silver_hr_scd2"), lost("build", status="Exited (0) 2 hours ago"))
    assert before_a_job(docker) == [["silver_hr_scd2", "build"]]
    assert "silver_hr_scd2, Up 3 minutes" in caplog.text
    assert "build, Exited (0) 2 hours ago" in caplog.text


def test_other_containers_are_left_alone(before_a_job):
    """A second platform on this computer, for example the one of the integration tests, and services of our own."""
    docker = PretendedDocker(
        lost("their_job", network="benefits-lakehouse-test"),
        lost("trino", label="com.docker.compose.service"),
    )
    before_a_job(docker)
    assert docker.removed == []


@pytest.mark.parametrize("answer", [404, 409], ids=["is gone", "is being removed"])
def test_a_lost_job_that_ends_in_that_moment_stops_nobody(before_a_job, answer):
    docker = PretendedDocker(lost("silver_hr_scd2"), lost("build"), answer=answer)
    assert before_a_job(docker) == [["silver_hr_scd2", "build"]]


def test_no_job_starts_next_to_one_that_cannot_be_stopped(before_a_job):
    from docker.errors import APIError

    with pytest.raises(APIError):
        before_a_job(PretendedDocker(lost("silver_hr_scd2"), answer=500))


def test_the_end_of_a_run_closes_its_steps_and_says_which_code_it_was(monkeypatch):
    from src.dags.helpers import callbacks
    from src.utils import postgres, run_log, settings

    done = []
    monkeypatch.setenv("CODE_VERSION", "a1b2c3d")
    monkeypatch.setattr(settings, "ops_db", lambda: None)
    monkeypatch.setattr(run_log, "close_abandoned", done.append)
    monkeypatch.setattr(postgres, "execute", lambda _db, sql, values: done.append((sql, values)))
    run = SimpleNamespace(dag_id="dag_hr_history", run_id="manual__1", start_date=None)
    callbacks.record_failure({"dag_run": run, "reason": "timed_out"})
    closed, (sql, values) = done
    assert closed == "dag_hr_history/manual__1"
    assert "code_version" in sql
    assert values == ("hr_history", "dag_hr_history", closed, "a1b2c3d", "failed", None, "timed_out")
