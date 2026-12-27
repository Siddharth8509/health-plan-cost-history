"""The building blocks of a dashboard: a title, a question in words and a query become a panel.

Panels in JSON are thousands of lines nobody can review. Here colours, units and layout are decided once.
Numbers in a sentence, lists and bars are HTML from the Business Text plugin, styled by docker/grafana/theme/theme.css.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

PLATFORM_DB = {"type": "grafana-postgresql-datasource", "uid": "platform-db"}
METRICS = {"type": "prometheus", "uid": "measurements"}
Panel = dict[str, Any]

# Colours for things, tested for colour-blind readers in this order. A thing keeps its colour on every page.
TEAL, AMBER, VIOLET, ROSE, BLUE, GREY = "#00919f", "#cf7f00", "#6d5ae6", "#d9567c", "#3f8fe0", "#7d8f96"
# Colours for good and bad, and for nothing else. They always come with a word.
GOOD, WARNING, BAD, NEUTRAL = "#01535a", "#7d4a00", "#a23544", "#4f646c"
COLOUR_OF = {
    "Chose a plan": TEAL, "Said no": AMBER, "Still deciding": VIOLET, "Missed the deadline": ROSE,
    "Enough": TEAL, "Too low": ROSE, "No allowance": GREY,
    "Company pays": TEAL, "Employee pays": AMBER,
    "Added": TEAL, "Changed": AMBER, "Removed": VIOLET,
    "Running": TEAL, "Waiting": AMBER, "Answered": TEAL, "Failed": ROSE, "Passed": TEAL,
    "Scheduler": AMBER, "Platform log": TEAL, "List of tables": VIOLET, "HR system": BLUE,
}  # fmt: skip


# ---------------------------------------------------------------------- queries
def sql(text: str, form: str = "table", ref: str = "A") -> dict[str, Any]:
    return {
        "refId": ref, "datasource": PLATFORM_DB, "format": form, "rawQuery": True, "editorMode": "code",
        "rawSql": " ".join(text.split()),
    }  # fmt: skip


def prom(expression: str, legend: str = "", ref: str = "A", table: bool = False) -> dict[str, Any]:
    query = {
        "refId": ref,
        "datasource": METRICS,
        "expr": expression,
        "legendFormat": legend,
        "editorMode": "code",
    }
    return query | ({"instant": True, "format": "table"} if table else {"range": True})


# ---------------------------------------------------------------------- words and numbers, as SQL
def amount(expression: str) -> str:
    """12345.6 as 12,346."""
    return f"to_char({expression}, 'FM999,999,999,990')"


def percent(part: str, whole: str) -> str:
    """A number from 0 to 100, for the length of a bar."""
    return f"coalesce(round(100.0 * ({part}) / nullif({whole}, 0)), 0)"


def percent_text(part: str, whole: str) -> str:
    """A share as people read it. 0% and 100% are only said when they are exactly true, and never about nothing."""
    return f"""CASE WHEN {whole} = 0 THEN '–' WHEN {part} > 0 AND 200.0 * {part} < {whole} THEN '<1%'
                 WHEN {part} < {whole} AND 200.0 * {part} >= 199.0 * {whole} THEN '>99%'
                 ELSE round((100.0 * {part} / {whole})::numeric) || '%' END"""


def counted(number: str, one: str, many: str) -> str:
    """1 employee, 2 employees."""
    return f"{amount(number)} || CASE WHEN {number} = 1 THEN ' {one}' ELSE ' {many}' END"


def figures(**numbers: str) -> str:
    """Gives a name to numbers that a sentence uses more than once. It goes in front of "SELECT ... FROM f"."""
    return f"WITH f AS (SELECT {', '.join(f'{number} AS {name}' for name, number in numbers.items())})"


def companies(topic: str, item: str, where: str) -> str:
    """At how many companies, for the end of a sentence. Nothing if only one company is looked at."""
    count = f"SELECT count(DISTINCT company) AS n FROM ops.business_figure WHERE topic = '{topic}' AND item = '{item}' AND {where}"
    return f"(SELECT CASE WHEN n > 1 THEN ' at ' || n || ' companies' ELSE '' END FROM ({count}) c)"


def ago(moment: str) -> str:
    """A moment as people say it. The limits are chosen so that "1 hours" can't happen."""
    seconds = f"EXTRACT(EPOCH FROM now() - {moment})"
    return f"""CASE WHEN {moment} IS NULL THEN 'never' WHEN {seconds} < 90 THEN 'just now'
                 WHEN {seconds} < 5400 THEN round({seconds} / 60) || ' minutes ago'
                 WHEN {seconds} < 172800 THEN round({seconds} / 3600) || ' hours ago'
                 ELSE round({seconds} / 86400) || ' days ago' END"""


def duration(seconds: str) -> str:
    """64.2 as "00000064|1 min 4 s". A table shows only what comes after the line, but sorts by all of it."""
    whole = f"greatest(round(({seconds})::numeric), 1)::int"
    return f"""CASE WHEN ({seconds}) IS NOT NULL THEN lpad({whole}::text, 8, '0') || '|' || CASE WHEN {whole} < 60 THEN {whole} || ' s'
                 WHEN {whole} < 3600 THEN {whole} / 60 || ' min ' || {whole} % 60 || ' s'
                 ELSE {whole} / 3600 || ' h ' || {whole} % 3600 / 60 || ' min' END END"""


def month(day: str) -> str:
    """Jan '26, Feb, Mar: the year only where it begins, because "Jan 26" looks like a day."""
    return f"""to_char({day}, 'Mon') || CASE WHEN {day} = min({day}) OVER () OR EXTRACT(MONTH FROM {day}) = 1
                 THEN to_char({day}, ' ''YY') ELSE '' END"""


def week(day: str) -> str:
    """The Monday of a week. With the year if there are so many weeks that the same Monday could come twice."""
    monday = f"date_trunc('week', {day})"
    return f"""to_char({monday}, 'FMDD Mon') || CASE WHEN max({monday}) OVER () - min({monday}) OVER () > interval '300 days'
                 THEN to_char({monday}, ' ''YY') ELSE '' END"""


# ---------------------------------------------------------------------- links
def go(page: str, card: str = "", **choices: str) -> str:
    """The address of a page, and of a card on it. docker/grafana/theme/theme.js scrolls to the card that is named after
    the #, and takes the plan year and the company along that are chosen now, unless `choices` has others."""
    chosen = "".join(f"&var-{name}={value}" for name, value in choices.items())
    return f"/d/{page}?kiosk&theme=light{chosen}" + (f"#{quote(card)}" if card else "")


# ---------------------------------------------------------------------- panels
def panel(
    kind: str, title: str, why: str, targets: list[dict[str, Any]], width: int, height: int, **more: Any
) -> Panel:
    return {
        "type": kind, "title": title, "description": why, "datasource": targets[0]["datasource"] if targets else None,
        "targets": targets, "gridPos": {"w": width, "h": height}, **more,
    }  # fmt: skip


def html(title: str, why: str, query: dict[str, Any], template: str, width: int, height: int, empty: str = "No data yet", small: bool = False) -> Panel:  # fmt: skip
    """Text made from the rows of a query. In the template, {{#each data}} goes through the rows. On a narrow window two
    small cards stand side by side, and the class says so while there is nothing in them yet."""
    return panel(
        "marcusolsson-dynamictext-panel", title, why, [query], width, height,
        fieldConfig={"defaults": {}, "overrides": []},
        options={"renderMode": "allRows", "content": " ".join(template.split()), "defaultContent": f'<p class="lh-empty{" small" if small else ""}">{empty}</p>',
                 "editor": {"language": "html", "format": "auto"}, "editors": [], "wrap": True,
                 "helpers": "", "afterRender": "", "styles": "", "status": "", "externalStyles": [], "contentPartials": []},
    )  # fmt: skip


def heading(title: str, query: dict[str, Any], height: int = 3) -> Panel:
    """The title of the page and one sentence that sums it up. `lead` may contain <b>, so it never holds data from outside.
    A page about one company has the columns `only` (its name) and `everybody` (the address of the page about all)."""
    result = html("", f"What the page {title} says, in one sentence.", query, f"""
        {{{{#each data}}}}<div class="lh-head"><h1 class="lh-title">{title}</h1>
        {{{{#if only}}}}<span class="lh-only">Only <b>{{{{only}}}}</b><a href="{{{{everybody}}}}">Show all companies</a></span>{{{{/if}}}}</div>
        <p class="lh-lead">{{{{{{lead}}}}}}</p>{{{{/each}}}}""", 24, height)  # fmt: skip
    return result | {"transparent": True}


def kpi(title: str, why: str, query: dict[str, Any], link: str = "", width: int = 6, height: int = 5) -> Panel:  # fmt: skip
    """One figure and what it means. Columns: value, note, and if wanted share (0 to 100) and tone (good, warn, bad).
    With a link the whole card leads to the place that has the details. If the column `quiet` is true there is nothing to
    see at that place, for example because the figure is 0, and the card is no link."""
    inside = """<div class="lh-value">{{value}}</div>
        {{#if share}}<div class="lh-meter"><i style="width:{{share}}%"></i></div>{{/if}}
        <div class="lh-note">{{note}}</div>"""
    # The plugin reads this as Markdown. A text that starts with a link would become a paragraph and lose the rest.
    card = f'<div class="lh-kpi {{{{tone}}}}">{inside}</div>'
    if link:
        linked = f'<div><a class="lh-kpi {{{{tone}}}}" href="{link}">{inside}</a></div>'
        card = f"{{{{#if quiet}}}}{card}{{{{else}}}}{linked}{{{{/if}}}}"
    return html(title, why, query, f"{{{{#each data}}}}{card}{{{{/each}}}}", width, height, small=True)


def measured(title: str, why: str, expression: str, value: str, note: str, link: str, meter: bool = False, tone: str = "") -> Panel:  # fmt: skip
    """The same card for a figure from Prometheus. The texts may use {{Value}} and the labels of the measurement."""
    bar = '<div class="lh-meter"><i style="width:{{Value}}%"></i></div>' if meter else ""
    return html(title, why, prom(expression, table=True), f"""
        {{{{#each data}}}}<div><a class="lh-kpi {tone}" href="{link}"><div class="lh-value">{value}</div>{bar}
        <div class="lh-note">{note}</div></a></div>{{{{/each}}}}""", 6, 5, "No measurement yet", small=True)  # fmt: skip


def states(title: str, why: str, query: dict[str, Any], width: int, height: int, empty: str = "No data yet", two: bool = False) -> Panel:  # fmt: skip
    """A list with a state on the right, if wanted in two columns. Columns: name, explanation, state, tone, detail, and
    if wanted link."""
    return html(title, why, query, f'<ul class="lh-list{" two" if two else ""}">' + """
        {{#each data}}<li><div><strong>{{#if link}}<a href="{{link}}">{{name}}</a>{{else}}{{name}}{{/if}}</strong><small>{{explanation}}</small></div>
        <div class="lh-side"><span class="lh-pill {{tone}}">{{state}}</span><small>{{detail}}</small></div></li>{{/each}}</ul>""",
                width, height, empty)  # fmt: skip


def bars(
    title: str, why: str, query: dict[str, Any], width: int, height: int, empty: str = "No data yet"
) -> Panel:
    """Horizontal bars with their names and figures written out. Columns: name, share (0 to 100), label, and if wanted
    note and tint. A `remark` in the first row is a sentence above the bars."""
    return html(title, why, query, """
        <div class="lh-bars">{{#each data}}{{#if remark}}<p class="lh-remark">{{remark}}</p>{{/if}}
        <div class="lh-bar"><span>{{name}}</span><b>{{label}}</b><small>{{note}}</small>
        <div class="lh-track"><i class="{{tint}}" style="width:{{share}}%"></i></div></div>{{/each}}</div>""", width, height, empty, small=True)  # fmt: skip


def split_bars(
    title: str,
    why: str,
    query: dict[str, Any],
    names: tuple[str, str],
    width: int,
    height: int,
    empty: str = "No data yet",
) -> Panel:
    """Horizontal bars in two parts. Columns: name, first, second (0 to 100), label, note."""
    return html(title, why, query, f"""
        <div class="lh-key"><span class="one">{names[0]}</span><span class="amber">{names[1]}</span></div>
        <div class="lh-bars">{{{{#each data}}}}<div class="lh-bar"><span>{{{{name}}}}</span><b>{{{{label}}}}</b><small>{{{{note}}}}</small>
        <div class="lh-track"><i style="width:{{{{first}}}}%"></i><i class="amber" style="width:{{{{second}}}}%"></i></div></div>{{{{/each}}}}</div>""",
                width, height, empty, small=True)  # fmt: skip


def series_colours() -> list[dict[str, Any]]:
    return [
        {"matcher": {"id": "byName", "options": name},
         "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": colour}}]}
        for name, colour in COLOUR_OF.items()
    ]  # fmt: skip


def columns(title: str, why: str, query: dict[str, Any], width: int = 12, height: int = 9, legend: bool = True,
            label_width: int = 44, empty: str = "No data yet") -> Panel:  # fmt: skip
    """Stacked columns. The first column of the query is the text below, every other one is a series. Labels that need
    more room than `label_width` pixels would touch each other; Grafana then leaves some out."""
    # Grafana writes the text for "no data" below every column whose name it leaves out
    left_out = {"matcher": {"id": "byType", "options": "string"}, "properties": [{"id": "noValue", "value": " "}]}  # fmt: skip
    return panel(
        "barchart", title, why, [query], width, height,
        fieldConfig={"defaults": {"unit": "locale", "min": 0, "decimals": 0, "noValue": empty, "color": {"mode": "fixed", "fixedColor": TEAL},
                                  "custom": {"fillOpacity": 100, "lineWidth": 0, "axisBorderShow": False, "axisSoftMin": 0, "gradientMode": "none"}},
                     "overrides": [*series_colours(), left_out]},
        options={"orientation": "vertical", "stacking": "normal", "barWidth": 0.72, "groupWidth": 0.72, "barRadius": 0.12, "showValue": "never",
                 "xTickLabelRotation": 0, "xTickLabelSpacing": label_width, "fullHighlight": True,
                 "legend": {"showLegend": legend, "displayMode": "list", "placement": "bottom", "calcs": []}, "tooltip": {"mode": "multi", "sort": "none"}},
    )  # fmt: skip


def lines(title: str, why: str, targets: list[dict[str, Any]], unit: str = "none", width: int = 12, height: int = 8,
          legend: bool = True, stacked_bars: bool = False, at_least: str = "", limit: float | None = None, room_for: float | None = None,
          empty: str = "Nothing was measured in this period") -> Panel:  # fmt: skip
    """Something over time. With stacked_bars, for things that are counted, one bar for each `at_least`, such as 30m.
    At `limit` an alert comes: a dashed line shows it, so that everybody sees how far away it is.
    `room_for` is what the axis has room for at least: otherwise one job more or less looks like a mountain."""
    custom: dict[str, Any] = {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 0, "showPoints": "never", "spanNulls": True,
                              "axisSoftMin": 0, "axisBorderShow": False}  # fmt: skip
    if stacked_bars:
        custom |= {"drawStyle": "bars", "fillOpacity": 100, "lineWidth": 0, "barWidthFactor": 0.7,
                   "stacking": {"mode": "normal", "group": "A"}}  # fmt: skip
    defaults: dict[str, Any] = {"unit": unit, "min": 0, "noValue": empty, "custom": custom, "color": {"mode": "fixed", "fixedColor": TEAL}}  # fmt: skip
    if unit in ("none", "locale"):
        defaults["decimals"] = 0
    if room_for is not None:
        custom["axisSoftMax"] = room_for
    if limit is not None:
        custom |= {"axisSoftMax": limit * 1.1, "thresholdsStyle": {"mode": "dashed"}}
        steps = [{"color": "transparent", "value": None}, {"color": BAD, "value": limit}]
        defaults["thresholds"] = {"mode": "absolute", "steps": steps}
    return panel(
        "timeseries", title, why, targets, width, height, **({"interval": at_least} if at_least else {}),
        fieldConfig={"defaults": defaults, "overrides": series_colours()},
        options={"legend": {"showLegend": legend, "displayMode": "list", "placement": "bottom"},
                 "tooltip": {"mode": "multi", "sort": "desc"}},
    )  # fmt: skip


# Words in tables that say how something went
WORDS = {
    "Done": GOOD, "Nothing new": NEUTRAL, "Running": VIOLET, "Failed": BAD,
    "Equal": GOOD, "Different": BAD, "Warning": WARNING, "Yes": GOOD, "Not yet": BAD, "No longer checked": NEUTRAL,
}  # fmt: skip


def table(
    title: str,
    why: str,
    query: dict[str, Any],
    width: int = 24,
    height: int = 10,
    units: dict[str, str] | None = None,
    widths: dict[str, int] | None = None,
    at_least: dict[str, int] | None = None,
    decimals: dict[str, int] | None = None,
    missing: dict[str, str] | None = None,
    words: tuple[str, ...] = (),
    durations: tuple[str, ...] = (),
    wrap: tuple[str, ...] = (),
    filters: tuple[str, ...] = (),
    links: dict[str, tuple[str, str]] | None = None,
    hide: tuple[str, ...] = (),
    short_titles: bool = False,
    empty: str = "Nothing to show",
) -> Panel:
    """A table people can sort. `units` formats numbers, `words` are the columns with a coloured state, `durations` those
    made with duration(), `wrap` those with long texts. `widths` are fixed, `at_least` are widths a column can grow from; on
    a phone the table then scrolls sideways instead of cutting names off. `filters` are the columns people can search in,
    `links` maps a column to a text and an address, and `hide` has the columns that only an address needs. With
    `short_titles` the title of a column stays on one line; Grafana keeps an empty line for them otherwise. A query should
    never return NULL: Grafana would show `empty` in that cell, unless `missing` has another text for its column. With a
    height of 15 exactly twelve rows fit on a page of the table; with most other heights it gets scroll bars as well."""
    overrides: list[dict[str, Any]] = []

    def override(column: str, *properties: tuple[str, Any]) -> None:
        overrides.append({"matcher": {"id": "byName", "options": column},
                          "properties": [{"id": name, "value": value} for name, value in properties]})  # fmt: skip

    for column in words:
        options = {
            word: {"color": colour, "text": word, "index": i}
            for i, (word, colour) in enumerate(WORDS.items())
        }
        override(
            column,
            ("mappings", [{"type": "value", "options": options}]),
            ("custom.cellOptions", {"type": "color-text"}),
        )
    for column in durations:
        only_the_words = {"pattern": r"/^\d+\|/", "result": {"text": "", "index": 0}}
        override(
            column, ("mappings", [{"type": "regex", "options": only_the_words}]), ("custom.align", "right")
        )
    for column in wrap:
        override(column, ("custom.wrapText", True))
    for column in filters:
        override(column, ("custom.filterable", True))
    for column, (text, address) in (links or {}).items():
        override(
            column, ("links", [{"title": text, "url": address, "targetBlank": address.startswith("http")}])
        )
    for column in hide:
        override(column, ("custom.hidden", True))
    for name, choices in (
        ("unit", units), ("custom.width", widths), ("custom.minWidth", at_least), ("decimals", decimals), ("noValue", missing),
    ):  # fmt: skip
        for column, value in (choices or {}).items():
            override(column, (name, value))
    return panel(
        "table", title, why, [query], width, height,
        fieldConfig={"defaults": {"noValue": empty, "custom": {"align": "auto", "filterable": False, "minWidth": 80, "wrapHeaderText": not short_titles}}, "overrides": overrides},
        options={"showHeader": True, "cellHeight": "sm", "enablePagination": True},
    )  # fmt: skip


def choice(
    name: str, label: str, query: str, everything: bool = False, hidden: bool = False
) -> dict[str, Any]:
    """A choice at the top of the page, such as the plan year. The first answer of the query is chosen."""
    options: dict[str, Any] = {
        "type": "query", "name": name, "label": label, "datasource": PLATFORM_DB, "query": query, "definition": query,
        "refresh": 1, "sort": 0, "multi": False, "includeAll": everything, "allowCustomValue": False, "options": [], "current": {},
        "hide": 2 if hidden else 0,
    }  # fmt: skip
    if everything:
        options["current"] = {"text": "All", "value": "$__all"}
    return options


# The periods people ask for here. Grafana's own list is much longer and starts with the last 5 minutes.
PERIODS = [
    {"display": f"Last {name}", "from": f"now-{length}", "to": "now"}
    for name, length in (("hour", "1h"), ("6 hours", "6h"), ("24 hours", "24h"), ("2 days", "2d"),
                         ("7 days", "7d"), ("30 days", "30d"), ("90 days", "90d"))
]  # fmt: skip


def dashboard(uid: str, title: str, about: str, panels: list[Panel], choices: list[dict[str, Any]] | None = None,
              period: str = "") -> dict[str, Any]:  # fmt: skip
    """Places the panels from left to right and top to bottom, 24 columns wide. Without a period there's no time to choose."""
    x = y = row_height = 0
    for i, p in enumerate(panels, 1):
        size = p["gridPos"]
        if x + size["w"] > 24:
            x, y, row_height = 0, y + row_height, 0
        p["id"], p["gridPos"] = i, {"x": x, "y": y, **size}
        x, row_height = x + size["w"], max(row_height, size["h"])
    # In the normal Grafana these links lead to the other pages. The project's own menu replaces them.
    links = [{"type": "dashboards", "title": "Pages", "tags": ["lakehouse"], "asDropdown": False}]
    return {
        "uid": uid, "title": title, "description": about, "tags": ["lakehouse"], "timezone": "browser", "schemaVersion": 41,
        "editable": False, "graphTooltip": 0, "refresh": "1m", "time": {"from": period or "now-24h", "to": "now"}, "links": links,
        "timepicker": {"hidden": not period, "quick_ranges": PERIODS, "refresh_intervals": ["1m", "5m", "15m", "1h"]}, "templating": {"list": choices or []}, "annotations": {"list": []}, "panels": panels,
    }  # fmt: skip
