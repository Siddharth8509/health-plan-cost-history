"""Asks the running Grafana every question on every dashboard, as a browser would, and checks every alert.

python -m tools.dashboards.live       (or: run.cmd test dashboards)

Grafana shows a wrong query as an empty panel, and an alert on a metric that doesn't exist just never fires.
Nobody notices either of them, until the day the alert was needed. This finds both.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tools.dashboards import DASHBOARDS
from tools.dashboards.blocks import PLATFORM_DB

GRAFANA = os.environ.get("GRAFANA_URL", "http://grafana:3000")
# Tables that are empty when all is well. Every other panel has something to say on a platform with data.
MAY_BE_EMPTY = {"What went wrong", "What we refused, and why", "Report checks that failed", "What changes most", "What changed in the HR system"}  # fmt: skip
# Words in a Prometheus query that aren't metrics: functions, and names of labels
NOT_METRICS = {
    "__name__", "max", "sum", "by", "or", "on", "rate", "increase", "label_replace", "vector", "bool", "job", "datname", "for", "absent", "min", "up",
    "count", "count_values", "group_left", "group_right", "whole", "round", "ceil", "floor", "avg_over_time", "clamp_min",
}  # fmt: skip


def call(path: str, body: dict[str, Any] | None = None) -> Any:
    login = base64.b64encode(f"admin:{os.environ['GRAFANA_ADMIN_PASSWORD']}".encode()).decode()
    headers = {"Authorization": f"Basic {login}", "Content-Type": "application/json"}
    request = Request(GRAFANA + path, json.dumps(body).encode() if body else None, headers)
    try:
        with urlopen(request, timeout=60) as answer:
            return json.load(answer)
    except HTTPError as error:  # a query that fails is an answer too
        return json.loads(error.read() or b"{}")


def ask(query: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """What went wrong (or nothing), and the tables that came back."""
    question = query | {"intervalMs": 60_000, "maxDataPoints": 500}
    answer = call("/api/ds/query", {"queries": [question], "from": "now-24h", "to": "now"})
    result = answer.get("results", {}).get(query["refId"], {})
    return result.get("error") or ("" if result else str(answer)[:300]), result.get("frames", [])


def values(frames: list[dict[str, Any]]) -> list[Any]:
    """The first column."""
    return frames[0]["data"]["values"][0] if frames and frames[0]["data"]["values"] else []


def fill_in(text: str, chosen: dict[str, list[Any]]) -> str:
    """Grafana's browser part replaces ${year:sqlstring}; the server doesn't, so it's done here."""
    for name, options in chosen.items():
        quoted = ",".join("'" + str(option).replace("'", "''") + "'" for option in options)
        text = text.replace(f"${{{name}:sqlstring}}", quoted or "''")
    return text


def rows_in(frames: list[dict[str, Any]]) -> int:
    return sum(len(frame["data"]["values"][0]) for frame in frames if frame["data"]["values"])


def holes_in(frames: list[dict[str, Any]], panel: dict[str, Any]) -> list[str]:
    """Columns with an empty cell. Grafana would write "Nothing to show" there, unless the column has a text of its own."""
    has_a_text = {
        override["matcher"]["options"]
        for override in panel["fieldConfig"]["overrides"]
        if any(prop["id"] == "noValue" for prop in override["properties"])
    }
    return [
        field["name"]
        for frame in frames
        for field, cells in zip(frame["schema"]["fields"], frame["data"]["values"], strict=True)
        if None in cells and field["name"] not in has_a_text
    ]


def metrics_in(expression: str) -> set[str]:
    # {__name__=~"up|pg_up"} asks for several metrics at once. A missing one is only a problem if all of them are missing.
    without_text = re.sub(r'"[^"]*"|\'[^\']*\'|\[[^\]]*\]', "", expression)
    return set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", without_text)) - NOT_METRICS


def problems() -> list[str]:
    found = []
    known = set(call("/api/datasources/proxy/uid/measurements/api/v1/label/__name__/values")["data"])
    asked = 0
    for name, build in DASHBOARDS.items():
        board = build()
        chosen: dict[str, list[Any]] = {}
        for choice in board["templating"]["list"]:
            query = {"refId": "A", "datasource": PLATFORM_DB, "format": "table", "rawSql": choice["query"]}
            error, frames = ask(query)
            found_options = values(frames)
            chosen[choice["name"]] = found_options if choice["includeAll"] else found_options[:1]
            if error or not chosen[choice["name"]]:
                found.append(f"{name}: the choice '{choice['name']}' is empty. {error}")
        for panel in board["panels"]:
            for target in panel["targets"]:
                asked += 1
                where = f"{name}, {panel['title'] or 'heading'}"
                if "rawSql" in target:
                    target = target | {"rawSql": fill_in(target["rawSql"], chosen)}
                error, frames = ask(target)
                if error:
                    found.append(f"{where}: {error}")
                elif not rows_in(frames) and panel["title"] not in MAY_BE_EMPTY:
                    found.append(f"{where}: no data")
                if panel["type"] == "table" and (holes := holes_in(frames, panel)):
                    found.append(f"{where}: empty cells in {', '.join(holes)}")
                missing = metrics_in(target.get("expr", "")) - known
                found += [f"{where}: Prometheus has no metric '{metric}'" for metric in sorted(missing)]
    groups = call("/api/prometheus/grafana/api/v1/rules")["data"]["groups"]
    rules = [rule for group in groups for rule in group["rules"]]
    for rule in rules:
        # unknown: not asked yet, in the first minute. An alert that keeps its last state says "ok" even without an answer.
        unanswered = any("Error" in alert["state"] for alert in rule.get("alerts") or [])
        if rule["health"] not in ("ok", "unknown") or unanswered:
            found.append(f"alert '{rule['name']}': no answer to its question. {rule.get('lastError', '')}")
        # The query of an SQL rule is a list of steps in JSON, the query of a Prometheus rule just its expression.
        query = rule["query"]
        steps = json.loads(query) if query.startswith("[") else [{"model": {"expr": query}}]
        for step in steps:
            missing = metrics_in(step.get("model", {}).get("expr", "")) - known
            found += [f"alert '{rule['name']}': Prometheus has no metric '{metric}'" for metric in missing]
    print(f"{asked} questions on {len(DASHBOARDS)} dashboards and {len(rules)} alerts, {len(found)} problems")
    return found


if __name__ == "__main__":
    bad = problems()
    print("\n".join(bad))
    sys.exit(1 if bad else 0)
