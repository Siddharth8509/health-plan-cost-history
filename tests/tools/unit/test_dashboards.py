"""Dashboards, alerts and the names people read must fit together: Grafana doesn't complain when they don't."""

import json
import re
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from src.sources.hr.tables import TABLES
from tools.dashboards import DASHBOARDS
from tools.dashboards.blocks import COLOUR_OF

PROJECT = Path(__file__).resolve().parents[3]
RULES = PROJECT / "monitoring/grafana/provisioning/alerting/rules.yml"
NAMES = (PROJECT / "docker/platform-db/sql/dashboards.sql").read_text(encoding="utf-8")
# The panel that explains each alert. Alerts point at a number, and numbers move when a panel is added.
EXPLAINED_BY = {
    "pipeline-failed": "What went wrong",
    "data-is-stale": "Is everything up to date?",
    "capture-stopped": "Last sign of life",
    "change-log-piling-up": "Changes the HR system keeps for us",
    "history-is-broken": "What we check",
    "data-differs": "Does our copy equal the HR system?",
    "columns-changed": "What we check",
    "dbt-test-failed": "Report checks that failed",
    "scheduler-down": "Services",
    "service-down": "Services",
    "many-records-refused": "What we refused, and why",
    "storage-nearly-full": "Room for more data",
    "cannot-check": "Services",
}


def rules() -> list[dict]:
    groups = yaml.safe_load(RULES.read_text(encoding="utf-8"))["groups"]
    return [rule for group in groups for rule in group["rules"]]


def labels(kind: str) -> dict[str, str]:
    return dict(re.findall(rf"\('{kind}', '([\w-]+)',\s*'((?:[^']|'')+)'", NAMES))


@pytest.mark.parametrize("name", DASHBOARDS)
def test_panels_have_a_title_an_explanation_and_a_place_of_their_own(name):
    board = DASHBOARDS[name]()
    assert board["uid"] == name
    taken = set()
    for i, panel in enumerate(board["panels"]):
        assert panel["title"] or i == 0, "only the heading of the page has no title"
        assert panel["description"], panel["title"]
        place = panel["gridPos"]
        assert place["x"] + place["w"] <= 24, panel["title"]
        cells = {
            (x, y)
            for x in range(place["x"], place["x"] + place["w"])
            for y in range(place["y"], place["y"] + place["h"])
        }
        assert not cells & taken, f"{panel['title']} lies on top of another panel"
        taken |= cells


def test_every_link_leads_to_a_page_and_a_card_that_exist():
    """A link to a card that was renamed goes to the top of the page, and nobody notices."""
    boards = {name: build() for name, build in DASHBOARDS.items()}
    titles = {name: {panel["title"] for panel in board["panels"]} for name, board in boards.items()}
    choices = {name: {c["name"] for c in board["templating"]["list"]} for name, board in boards.items()}
    seen = 0
    for name, board in boards.items():
        for page, chosen, card in re.findall(
            r"/d/([a-z]+)\?kiosk([^#\"'\\]*)(?:#([^\"'\\]+))?", json.dumps(board)
        ):
            seen += 1
            assert page in DASHBOARDS, f"{name} links to {page}"
            assert not card or unquote(card) in titles[page], f"{name} links to {card} on {page}"
            assert set(re.findall(r"var-(\w+)=", chosen)) <= choices[page], f"{name}: {chosen}"
        for card in re.findall(r'href=\\"#([^\"\\]+)', json.dumps(board)):
            seen += 1
            assert card in titles[name], f"{name} links to {card}"
    assert seen > 20


def test_every_alert_links_to_the_panel_that_explains_it():
    panels = {
        name: {panel["id"]: panel["title"] for panel in build()["panels"]}
        for name, build in DASHBOARDS.items()
    }
    assert {rule["uid"] for rule in rules()} == set(EXPLAINED_BY)
    for rule in rules():
        notes = rule["annotations"]
        linked = panels[notes["__dashboardUid__"]][int(notes["__panelId__"])]
        assert linked == EXPLAINED_BY[rule["uid"]], rule["title"]
        assert notes["summary"], rule["title"]
        assert notes["description"], rule["title"]


def test_a_missing_answer_never_looks_like_good_or_bad_news():
    """With "Error" Grafana sends "DatasourceError", and reports an alert as solved that is still true."""
    answers = {rule["uid"]: rule["execErrState"] for rule in rules()}
    assert answers.pop("cannot-check") == "Alerting"
    assert set(answers.values()) == {"KeepLast"}


def test_alerts_and_their_emails_have_no_dollar_sign():
    """Grafana replaces $NAME in provisioning files with an environment variable."""
    for file in RULES.parent.glob("*.yml"):
        assert "$" not in file.read_text(encoding="utf-8"), file.name


def test_everything_the_jobs_record_has_a_name_in_words():
    code = "\n".join(file.read_text(encoding="utf-8") for file in (PROJECT / "src").rglob("*.py"))
    recorded = set(re.findall(r'^PIPELINE = "(\w+)"', code, re.MULTILINE))
    recorded |= set(re.findall(r'job_run\(\s*"(\w+)"', code))
    dags = {file.stem.removeprefix("dag_") for file in (PROJECT / "src/dags").glob("dag_*.py")}
    assert recorded | dags <= set(labels("pipeline"))
    assert set(re.findall(r'job_run\(\s*(?:\w+|"\w+"), "(\w+)"', code)) <= set(labels("step"))
    assert set(re.findall(r'record_check\(\s*"(\w+)"', code)) <= set(labels("check"))
    assert set(TABLES) <= set(labels("table"))


def test_titles_and_names_have_no_jargon():
    """People who read these pages don't know what a DAG or a watermark is."""
    jargon = re.compile(
        r"\b(dags?|dbt|scd2?|bronze layer|silver layer|gold|watermark|slot|lsn|wal|etl|cdc|upsert|trino|iceberg|minio|\w+_\w+)\b",
        re.IGNORECASE,
    )
    shown = [panel["title"] for build in DASHBOARDS.values() for panel in build()["panels"]]
    shown += [rule["title"] for rule in rules()]
    shown += [name for kind in ("pipeline", "step", "table", "check") for name in labels(kind).values()]
    assert not [text for text in shown if jargon.search(re.sub(r"\$\{\w+\}", "", text))]


def test_a_series_never_has_the_default_colour_by_accident():
    """A name in a query without a colour of its own would look like another series."""
    for build in DASHBOARDS.values():
        for panel in build()["panels"]:
            if panel["type"] in ("barchart", "timeseries"):
                names = [
                    name
                    for target in panel["targets"]
                    for name in re.findall(r'AS "([^"]+)"', target.get("rawSql", ""))
                    or [target.get("legendFormat")]
                ]
                series = [name for name in names if name not in ("Month", "Week")]
                assert len(series) == 1 or set(series) <= set(COLOUR_OF), panel["title"]
