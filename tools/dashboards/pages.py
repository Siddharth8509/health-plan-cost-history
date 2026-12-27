"""The six pages. Each answers one question a person has, in the words that person uses.

Overview: is everything all right?   Enrollment: who chose what?   Allowances: do companies pay enough?
Updates: is the data fresh?          Accuracy: can I trust it?      System: does the machine cope?

The first three show business figures. dbt works them out (mrt_business_figures) and they contain no personal data.
Every sentence has to be true on every day: also when there is nothing, one of something, or nothing loaded yet.
"""

from __future__ import annotations

from typing import Any

from src.utils.settings import BUSINESS_TIME_ZONE
from tools.dashboards.blocks import (
    ago,
    amount,
    bars,
    choice,
    columns,
    companies,
    counted,
    dashboard,
    duration,
    figures,
    go,
    heading,
    html,
    kpi,
    lines,
    measured,
    month,
    panel,
    percent,
    percent_text,
    prom,
    split_bars,
    sql,
    states,
    table,
    week,
)  # fmt: skip

# ---------------------------------------------------------------------- pieces of SQL used more than once
LOADED = "EXISTS (SELECT 1 FROM ops.platform_state WHERE name = 'history_loaded')"
NO_FIGURES = "NOT EXISTS (SELECT 1 FROM ops.business_figure)"
NEVER_COPIED = "NOT EXISTS (SELECT 1 FROM ops.capture_status)"
NOTHING_CAME = "NOT EXISTS (SELECT 1 FROM ops.job_run WHERE layer = 'bronze')"
NOTHING_YET = "There are no figures yet. The page Overview says how far the first load is."
# How the newest first load is going. A run is only written down when it ends; until then there are just its steps.
FIRST_LOAD = """(SELECT CASE WHEN count(*) = 0 THEN 'none' ELSE coalesce(max(status) FILTER (WHERE layer = 'dag'), 'running') END AS status, min(started_at) AS started
                 FROM ops.job_run WHERE airflow_run_id = (SELECT airflow_run_id FROM ops.job_run WHERE airflow_run_id LIKE 'dag_load_history/%' ORDER BY id DESC LIMIT 1))"""
# Where each kind of data stands: which run, step and table say that it is new, and how old it may be. For the reports
# only the publication counts: dbt can also run without changing anything.
SOURCES = """(VALUES ('hr_history', 'hr_history', 'gold', NULL, interval '2 hours'), ('plan_feed', 'plan_feed', 'gold', NULL, interval '26 hours'),
               ('recommendations', 'recommendations', 'serving', NULL, interval '26 hours'), ('dbt_reports', 'reports', 'dbt', 'reports', interval '26 hours'),
               ('data_quality', 'quality', 'check', NULL, interval '26 hours')) AS s (dag, pipeline, step, only_table, allowed)"""
# Updates run on time and find nothing new when the copying service is down. That looks fresh and isn't.
NO_CONTACT = (
    "(SELECT coalesce(max(heartbeat_at) < now() - interval '5 minutes', false) FROM ops.capture_status)"
)
# While the first load runs, everything is as old as the piece of the past it has reached: that is not "up to date".
UP_TO_DATE = f"""
    SELECT s.dag, l.label AS name, l.explanation, l.sort_order,
      CASE WHEN NOT {LOADED} THEN CASE WHEN (SELECT status FROM {FIRST_LOAD} f) = 'running' THEN 'Loading' ELSE 'Not yet' END
           WHEN run.status = 'failed' THEN 'Failed' WHEN s.dag = 'hr_history' AND {NO_CONTACT} THEN 'Cut off' WHEN busy.id IS NOT NULL THEN 'Updating now' WHEN done.at IS NULL THEN 'Not yet'
           WHEN now() - done.at > s.allowed THEN 'Late' ELSE 'Up to date' END AS state,
      done.at, coalesce(now() - done.at > s.allowed, false) AS late
    FROM {SOURCES}
    JOIN ops.label l ON l.kind = 'pipeline' AND l.name = s.dag
    LEFT JOIN LATERAL (SELECT max(finished_at) AS at FROM ops.job_run
                       WHERE pipeline = s.pipeline AND layer = s.step AND status IN ('success', 'skipped')
                         AND table_name = coalesce(s.only_table, table_name)) done ON true
    LEFT JOIN LATERAL (SELECT status FROM ops.job_run WHERE pipeline = s.dag AND layer = 'dag' ORDER BY id DESC LIMIT 1) run ON true
    LEFT JOIN LATERAL (SELECT id FROM ops.job_run WHERE pipeline = s.pipeline AND status = 'running'
                       AND started_at > now() - interval '1 hour' LIMIT 1) busy ON true"""
TONE = """CASE WHEN state IN ('Failed', 'Cut off') THEN 'bad' WHEN state = 'Late' THEN 'warn' WHEN state IN ('Updating now', 'Loading') THEN 'busy'
               WHEN state = 'Not yet' THEN 'idle' ELSE '' END"""
LAST_CHECKS = "(SELECT DISTINCT ON (check_name, table_name) * FROM ops.data_check ORDER BY check_name, table_name, id DESC)"
LAST_BUILD = """(SELECT invocation_id FROM ops.dbt_result WHERE resource_type IN ('test', 'model')
                 GROUP BY invocation_id HAVING count(*) > 50 ORDER BY max(run_at) DESC LIMIT 1)"""
NEWEST_YEAR = "(SELECT max(plan_year) FROM ops.business_figure WHERE topic = 'enrollment')"
THIS_MONTH = f"date_trunc('month', now() AT TIME ZONE '{BUSINESS_TIME_ZONE}')::date"
CHOSEN_YEAR = "nullif(${year:sqlstring}, '')::int"  # a number, whatever somebody writes into the address
YEAR = f"plan_year = {CHOSEN_YEAR}"
# As a list and not with IN (), which is an error as long as there is no company to choose
CHOSEN_COMPANIES = "ARRAY[${company:sqlstring}]::text[]"
COMPANY = f"company = ANY({CHOSEN_COMPANIES})"
ONE_COMPANY = f"cardinality({CHOSEN_COMPANIES}) = 1"


def total(topic: str, item: str = "", where: str = "true") -> str:
    """The sum of one business figure."""
    only = f"AND item = '{item}'" if item else ""
    return f"(SELECT coalesce(sum(value), 0)::numeric FROM ops.business_figure WHERE topic = '{topic}' {only} AND {where})"


def one_company(page: str, **choices: str) -> str:
    """The columns `only` and `everybody` of a heading, for a page about one company."""
    return f"""CASE WHEN {ONE_COMPANY} AND NOT {NO_FIGURES} THEN ({CHOSEN_COMPANIES})[1] END AS only,
               '{go(page, **choices, company="$__all")}' AS everybody"""


def first(options: dict[str, str], otherwise: str) -> str:
    """Which companies a table starts with. The options are the names of its columns, as people choose them at the top."""
    cases = " ".join(f"""WHEN '{name}' THEN "{column}\"""" for name, column in options.items())
    return f"""ORDER BY CASE ${{first:sqlstring}} {cases} END DESC, "{otherwise}" DESC, "Company\""""


def start_with(options: dict[str, str]) -> dict[str, Any]:
    names = ", ".join(f"('{name}', {place})" for place, name in enumerate(options))
    return choice(
        "first", "Start with", f"SELECT name FROM (VALUES {names}) AS t (name, place) ORDER BY place"
    )


ENROLLMENT_ORDER = {
    "Still deciding": "Still deciding",
    "Need a call": "Need a call",
    "Missed the deadline": "Missed the deadline",
    "Largest companies": "Invited",
}
ALLOWANCE_ORDER = {"Too low": "Too low", "Can cost a fine": "Can cost a fine", "Missing per month": "Missing per month",
                   "Too low next month": "Too low next month", "Largest companies": "Employees"}  # fmt: skip


# The same colour as in the charts, for the groups that also appear there
TINT = "CASE item WHEN 'Said no' THEN 'amber' WHEN 'Still deciding' THEN 'violet' WHEN 'Missed the deadline' THEN 'rose' WHEN 'Invitation cancelled' THEN 'grey' ELSE '' END"
WHEN = "time:D MMM, HH:mm"
DOLLARS = "currency:financial:$"  # $1,004. The usual unit makes $1.00K of it


def result(status: str) -> str:
    return f"""CASE {status} WHEN 'success' THEN 'Done' WHEN 'skipped' THEN 'Nothing new' WHEN 'running' THEN 'Running' ELSE 'Failed' END"""


def sentence(expression: str) -> str:
    """The same text, with a capital letter in front."""
    return f"upper(left({expression}, 1)) || substr({expression}, 2)"


def named(kind: str, column: str, alias: str) -> str:
    return f"LEFT JOIN ops.label {alias} ON {alias}.kind = '{kind}' AND {alias}.name = {column}"


# ---------------------------------------------------------------------- Overview
def overview() -> dict[str, Any]:
    newest = f"plan_year = {NEWEST_YEAR}"
    advised = f"{newest} AND item <> 'Another plan'"
    this_month = f"day = {THIS_MONTH}"
    return dashboard("overview", "Overview", "Is everything all right?", [
        heading("Overview", sql(f"""
            WITH s AS ({UP_TO_DATE}),
              c AS (SELECT count(*) FILTER (WHERE NOT passed) AS wrong, sum(checked_count) FILTER (WHERE check_name = 'source_vs_gold') AS compared FROM {LAST_CHECKS} x),
              r AS (SELECT count(*) AS wrong FROM ops.dbt_result WHERE status IN ('fail', 'error', 'runtime error') AND invocation_id = {LAST_BUILD})
            SELECT CASE WHEN NOT {LOADED} THEN CASE load.status
                WHEN 'running' THEN 'The first load is running. It started <b>' || {ago("load.started")} || '</b> and usually takes less than an hour. Until it is done the figures are about the past, or missing.'
                WHEN 'failed' THEN 'The first load stopped with an error. The page Updates says why, under "What went wrong".'
                ELSE 'Nothing has been loaded yet. Start the first load with <b>run.cmd load-history</b>. It usually takes less than an hour.' END
              WHEN (SELECT count(*) FROM s WHERE late OR state IN ('Failed', 'Cut off')) + c.wrong + r.wrong > 0
                THEN 'Something needs your attention. The lists below say what.'
              WHEN (SELECT count(*) FROM s WHERE state = 'Not yet') > 0
                THEN 'Nothing is wrong. Still to come for the first time: <b>' || (SELECT string_agg(name, '</b> and <b>' ORDER BY sort_order) FROM s WHERE state = 'Not yet') || '</b>.'
              ELSE 'All data is up to date. The HR data was refreshed <b>' || (SELECT {ago("at")} FROM s WHERE sort_order = 1) || '</b>'
                || coalesce(', and all <b>' || {amount("c.compared")} || '</b> of its records equal the HR system.', '.') END AS lead
            FROM c, r, {FIRST_LOAD} load""")),
        kpi("People with health insurance", "Employees and family members who are covered today.", sql(f"""
            {figures(people=total("covered_today", "People"), employees=total("covered_today", "Employees"),
                     places="(SELECT count(DISTINCT company) FROM ops.business_figure WHERE topic = 'covered_today' AND value > 0)")}
            SELECT {amount("people")} AS value, {counted("employees", "employee", "employees")} || ' and their families, at ' || {counted("places", "company", "companies")} || '.' AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("enrollment")),
        kpi("Chose a plan for ${newest}", "Employees who picked a health plan in the newest yearly enrollment.", sql(f"""
            {figures(chose=total("enrollment", "Chose a plan", newest), invited=total("enrollment", "", newest), deciding=total("enrollment", "Still deciding", newest))}
            SELECT {amount("chose")} AS value, {percent("chose", "invited")} AS share, 'of ' || {amount("invited")} || ' who were invited. '
              || CASE WHEN deciding = 0 THEN 'The others said no or missed the deadline.' WHEN deciding = 1 THEN '1 is still deciding.' ELSE {amount("deciding")} || ' are still deciding.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("enrollment", "Company by company")),
        kpi("Took one of our five picks", "Of the employees who chose a plan and had our advice in front of them.", sql(f"""
            {figures(took=total("advice", "", advised), everybody=total("advice", "", newest), best=total("advice", "Our first pick", newest), plans=total("plans_compared", "", newest))}
            SELECT {percent_text("took", "everybody")} AS value, {percent("took", "everybody")} AS share,
              CASE WHEN everybody = 0 THEN 'Nobody has chosen with our advice in front of them yet.'
                ELSE {amount("best")} || ' took the very first one. We compare ' || round(plans) || ' plans for each.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("enrollment", "Did they take our advice?")),
        kpi("Allowance too low", "Employees who would pay more for basic insurance than the law calls affordable. Companies with 50 or more employees can be fined for their full-time staff.", sql(f"""
            {figures(low=total("allowance", "Too low", this_month), everybody=total("allowance", "", this_month), fine=total("allowance_fine", "Too low", this_month))}
            SELECT {amount("low")} AS value, CASE WHEN low > 0 THEN 'warn' END AS tone,
              CASE WHEN low = 0 THEN 'Nobody''s allowance is too low this month.' ELSE 'employees this month, or ' || {percent_text("low", "everybody")} || '. For ' || {amount("fine")} || ' of them the company can be fined.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("allowances", "Company by company")),
        columns("Employees with health insurance", "Counted on the 1st of each month.", sql(f"""
            SELECT {month("day")} AS "Month", sum(value) AS "Employees" FROM ops.business_figure
            WHERE topic = 'covered_by_month' AND day <= {THIS_MONTH} AND day > {THIS_MONTH} - interval '12 months' GROUP BY day ORDER BY day"""), legend=False),
        columns("Choices for ${newest}, week by week", "Weeks start on Monday. People who missed the deadline made no choice, so they aren't in here.", sql(f"""
            SELECT {week("day")} AS "Week", sum(chose) AS "Chose a plan", sum(no) AS "Said no" FROM (
              SELECT date_trunc('week', day) AS day, sum(value) FILTER (WHERE item = 'Chose a plan') AS chose, sum(value) FILTER (WHERE item = 'Said no') AS no
              FROM ops.business_figure WHERE topic = 'decided' AND {newest} GROUP BY 1) w GROUP BY day ORDER BY day"""), label_width=56),
        states("Is everything up to date?", "What the platform keeps fresh, and when it last did.", sql(f"""
            SELECT name, explanation, state, {TONE} AS tone, CASE WHEN at IS NULL THEN 'No update yet' ELSE 'Last update: ' || {ago("at")} END AS detail,
              CASE dag WHEN 'data_quality' THEN '{go("accuracy")}' ELSE '{go("updates", "Latest updates")}' END AS link
            FROM ({UP_TO_DATE}) s ORDER BY sort_order"""), 14, 12),
        panel("alertlist", "Needs attention", "Alerts that are on right now. An email is sent as well.", [], 10, 12,
              options={"viewMode": "list", "groupMode": "default", "maxItems": 10, "sortOrder": 3, "alertInstanceLabelFilter": "",
                       "stateFilter": {"firing": True, "pending": False, "noData": True, "normal": False, "error": True}}),
    ], choices=[
        choice("newest", "", "SELECT coalesce(max(plan_year)::text, 'the new year') FROM ops.business_figure WHERE topic = 'enrollment'", hidden=True),
    ])  # fmt: skip


# ---------------------------------------------------------------------- Enrollment
def enrollment() -> dict[str, Any]:
    here = f"{YEAR} AND {COMPANY}"
    advised = f"{here} AND item <> 'Another plan'"
    nobody = "No figures to show"

    def shares(topic: str) -> str:
        """Each answer with its share of all answers, for a list of bars."""
        return f"""SELECT item AS name, {TINT} AS tint, {percent("people", "everybody")} AS share, {amount("people")} AS label, {percent_text("people", "everybody")} AS note
                   FROM (SELECT item, sort_order, sum(value) AS people, sum(sum(value)) OVER () AS everybody
                         FROM ops.business_figure WHERE topic = '{topic}' AND {here} GROUP BY item, sort_order) t ORDER BY sort_order"""

    return dashboard("enrollment", "Enrollment", "Who chose what, and what does it cost?", [
        heading("Enrollment", sql(f"""
            {figures(invited=total("enrollment", "", here), chose=total("enrollment", "Chose a plan", here), no=total("enrollment", "Said no", here),
                     missed=total("enrollment", "Missed the deadline", here), deciding=total("enrollment", "Still deciding", here),
                     cancelled=total("enrollment", "Invitation cancelled", here))}
            SELECT CASE WHEN {NO_FIGURES} THEN '{NOTHING_YET}' WHEN invited = 0 THEN 'Nobody was invited to choose a health plan for ' || {CHOSEN_YEAR} || '.'
              ELSE '<b>' || {amount("invited")} || '</b>' || CASE WHEN invited = 1 THEN ' employee was' ELSE ' employees were' END || ' invited to choose a health plan for ' || {CHOSEN_YEAR}
                || '. <b>' || {amount("chose")} || '</b> did, <b>' || {amount("no")} || '</b> said no, '
                || CASE WHEN cancelled = 0 THEN '' ELSE '<b>' || {counted("cancelled", "</b> invitation was", "</b> invitations were")} || ' cancelled, ' END
                || CASE WHEN deciding = 0 THEN 'and <b>' || {amount("missed")} || '</b> missed the deadline.'
                     ELSE '<b>' || {amount("missed")} || '</b> missed the deadline, and <b>' || {amount("deciding")} || '</b>' || CASE WHEN deciding = 1 THEN ' is' ELSE ' are' END || ' still deciding.' END
              END AS lead, {one_company("enrollment", year="${year}")} FROM f""")),
        kpi("Chose a plan", "Out of everybody who was invited.", sql(f"""
            {figures(chose=total("enrollment", "Chose a plan", here), invited=total("enrollment", "", here), waiting=total("progress", "Waiting for the insurer", here), cancelled=total("progress", "Cancelled before it started", here))}
            SELECT {percent_text("chose", "invited")} AS value, {percent("chose", "invited")} AS share, CASE WHEN invited = 0 THEN 'Nobody was invited.' ELSE {amount("chose")} || ' of ' || {amount("invited")} || '. ' END
              || CASE WHEN chose = 0 THEN '' WHEN waiting + cancelled = 0 THEN 'The insurers have confirmed all of them.'
                   WHEN waiting = 0 THEN {amount("cancelled")} || CASE WHEN cancelled = 1 THEN ' was' ELSE ' were' END || ' cancelled before the start.' WHEN waiting = 1 THEN '1 is waiting for the insurer to confirm.'
                   ELSE {amount("waiting")} || ' are waiting for the insurer to confirm.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), "#" + "Where everybody stands"),
        kpi("Still deciding", "Their enrollment window is open. A reminder helps.", sql(f"""
            {figures(deciding=total("enrollment", "Still deciding", here))}
            SELECT {amount("deciding")} AS value, deciding = 0 AS quiet, CASE WHEN deciding = 0 THEN 'Nobody''s enrollment window is open.'
              ELSE CASE WHEN deciding = 1 THEN 'employee' ELSE 'employees' END || {companies("enrollment", "Still deciding", here)} || ' can still choose. A reminder helps.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("enrollment", "Company by company", first="Still deciding")),
        kpi("Took one of our five picks", "Out of the people who chose a plan and had our advice in front of them.", sql(f"""
            {figures(took=total("advice", "", advised), everybody=total("advice", "", here))}
            SELECT {percent_text("took", "everybody")} AS value, {percent("took", "everybody")} AS share,
              CASE WHEN everybody = 0 THEN 'Nobody chose with our advice in front of them.' ELSE {amount("took")} || ' of ' || {counted("everybody", "person", "people")} || '.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("enrollment", "Did they take our advice?")),
        kpi("Need a call", "The insurer changed the plan after they chose it: a new deductible, a new yearly limit, or the plan isn't sold any more.", sql(f"""
            {figures(people=total("needs_a_call", "", here))}
            SELECT {amount("people")} AS value, people = 0 AS quiet, CASE WHEN people > 0 THEN 'warn' END AS tone,
              CASE WHEN people > 0 THEN 'The insurer changed their plan after they chose it, so what they were told isn''t true any more.'
                ELSE 'No insurer changed a plan after somebody chose it.' || coalesce((SELECT ' For ' || plan_year || ' it''s ' || {amount("sum(value)")} || '.' FROM ops.business_figure
                       WHERE topic = 'needs_a_call' AND {COMPANY} GROUP BY plan_year HAVING sum(value) > 0 ORDER BY plan_year DESC LIMIT 1), '') END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("enrollment", "Company by company", first="Need a call")),
        bars("Where everybody stands", "Every invited employee is in exactly one group.", sql(shares("enrollment")), 8, 9, nobody),
        columns("When people decided", "Per week, from Monday. There's a rush just before every deadline.", sql(f"""
            SELECT {week("day")} AS "Week", sum(chose) AS "Chose a plan", sum(no) AS "Said no" FROM (
              SELECT date_trunc('week', day) AS day, sum(value) FILTER (WHERE item = 'Chose a plan') AS chose, sum(value) FILTER (WHERE item = 'Said no') AS no
              FROM ops.business_figure WHERE topic = 'decided' AND {here} GROUP BY 1) w GROUP BY day ORDER BY day"""), 16, label_width=64, empty=nobody),
        bars("Did they take our advice?", "We rank the five best plans for each household.", sql(shares("advice")), 8, 11, nobody),
        split_bars("What each kind of plan costs", "Average price per employee and month, families included. Bronze has low prices and high bills at the doctor, platinum the other way round. But the price also depends on age, family and home: if mostly large or older families take bronze, its average is higher than that of silver.", sql(f"""
            SELECT item AS name, round(100 * company / max(company + employee) OVER ()) AS first, round(100 * employee / max(company + employee) OVER ()) AS second,
              '$' || {amount("company")} || ' + $' || {amount("employee")} AS label, {counted("people", "person", "people")} AS note
            FROM (SELECT item, sort_order, sum(value) FILTER (WHERE topic = 'plan_level') AS people,
                    sum(value) FILTER (WHERE topic = 'company_pays') / nullif(sum(value) FILTER (WHERE topic = 'plan_level'), 0) AS company,
                    sum(value) FILTER (WHERE topic = 'employee_pays') / nullif(sum(value) FILTER (WHERE topic = 'plan_level'), 0) AS employee
                  FROM ops.business_figure WHERE topic IN ('plan_level', 'company_pays', 'employee_pays') AND {here} GROUP BY 1, 2) t ORDER BY sort_order"""),
                   ("Company pays", "Employee pays"), 8, 11, nobody),
        bars("Which insurers they chose", "The six most chosen ones, and the rest together.", sql(f"""
            SELECT name, {percent("people", "everybody")} AS share, {amount("people")} AS label, {percent_text("people", "everybody")} AS note FROM (
              SELECT CASE WHEN place <= 6 THEN item ELSE 'All others' END AS name, sum(people) AS people, sum(sum(people)) OVER () AS everybody, min(place) AS place
              FROM (SELECT item, sum(value) AS people, row_number() OVER (ORDER BY sum(value) DESC, item) AS place
                    FROM ops.business_figure WHERE topic = 'insurer' AND {here} GROUP BY item) t GROUP BY 1) u ORDER BY place"""), 8, 11, nobody),
        table("Company by company", "Click on a company to see only that one, and on a column to sort. Choose at the top which companies come first.", sql(f"""
            SELECT * FROM (SELECT company AS "Company", sum(value) FILTER (WHERE topic = 'enrollment') AS "Invited",
              round((100 * coalesce(sum(value) FILTER (WHERE topic = 'enrollment' AND item = 'Chose a plan'), 0) / nullif(sum(value) FILTER (WHERE topic = 'enrollment'), 0))::numeric) AS "Chose a plan",
              coalesce(sum(value) FILTER (WHERE topic = 'enrollment' AND item = 'Still deciding'), 0) AS "Still deciding",
              coalesce(sum(value) FILTER (WHERE topic = 'enrollment' AND item = 'Missed the deadline'), 0) AS "Missed the deadline",
              round((100 * coalesce(sum(value) FILTER (WHERE topic = 'advice' AND item <> 'Another plan'), 0) / nullif(sum(value) FILTER (WHERE topic = 'advice'), 0))::numeric) AS "Took our advice",
              coalesce(sum(value) FILTER (WHERE topic = 'needs_a_call'), 0) AS "Need a call",
              round((sum(value) FILTER (WHERE topic = 'company_pays') / nullif(sum(value) FILTER (WHERE topic = 'plan_level'), 0))::numeric) AS "Company pays",
              round((sum(value) FILTER (WHERE topic = 'employee_pays') / nullif(sum(value) FILTER (WHERE topic = 'plan_level'), 0))::numeric) AS "Employee pays"
            FROM ops.business_figure WHERE topic IN ('enrollment', 'advice', 'needs_a_call', 'plan_level', 'company_pays', 'employee_pays') AND {here}
            GROUP BY company) t {first(ENROLLMENT_ORDER, "Invited")}"""), 24, 15, filters=("Company",),
              links={"Company": ("Show only this company", go("enrollment", year="${year}", company="${__value.raw:percentencode}"))}, units={"Chose a plan": "percent", "Took our advice": "percent", "Company pays": DOLLARS, "Employee pays": DOLLARS},
              missing={"Took our advice": "–", "Company pays": "–", "Employee pays": "–"}, widths={"Company": 210, "Missed the deadline": 95}, at_least=dict.fromkeys(("Invited", "Chose a plan", "Still deciding", "Took our advice", "Need a call", "Company pays", "Employee pays"), 76), empty="No figures to show"),
    ], choices=[
        choice("year", "Plan year", f"SELECT DISTINCT plan_year FROM ops.business_figure WHERE topic = 'enrollment' UNION SELECT EXTRACT(YEAR FROM now() + interval '2 months')::int WHERE {NO_FIGURES} ORDER BY 1 DESC"),
        choice("company", "Company", f"SELECT DISTINCT company FROM ops.business_figure WHERE topic = 'enrollment' UNION SELECT 'No companies yet' WHERE {NO_FIGURES} ORDER BY 1", everything=True),
        start_with(ENROLLMENT_ORDER),
    ])  # fmt: skip


# ---------------------------------------------------------------------- Allowances
def allowances() -> dict[str, Any]:
    now, following = (
        f"day = {THIS_MONTH} AND {COMPANY}",
        f"day = ({THIS_MONTH} + interval '1 month')::date AND {COMPANY}",
    )
    low, low_next = total("allowance", "Too low", now), total("allowance", "Too low", following)
    fine, missing = total("allowance_fine", "", now), total("allowance_missing", "", now)
    everybody, nothing = total("allowance", "", now), total("allowance", "No allowance", now)
    enough = total("allowance", "Enough", now)
    nobody = "Nobody is offered insurance this month"  # a company whose first plan year hasn't started yet
    without = f"""{counted("nothing", "employee gets", "employees get")} || ' no allowance at all.'"""
    # An unknown pay, or no silver plan near the home. That is neither enough nor too little, and must not count as "enough".
    unsure = "(everybody - enough - low - nothing)"
    unknown = f"""'For ' || {counted(unsure, "employee", "employees")} || ' we can''t tell, because a fact is missing or no silver plan is sold near them.'"""
    besides = f"""CASE WHEN nothing > 0 THEN ' ' || {without} ELSE '' END || CASE WHEN {unsure} > 0 THEN ' ' || {unknown} ELSE '' END"""
    limits = """(SELECT string_agg('<b>' || value || '%</b> in ' || plan_year, ', ' ORDER BY plan_year)
                 FROM ops.business_figure WHERE topic = 'allowance_limit')"""
    return dashboard("allowances", "Allowances", "Do companies pay enough?", [
        heading("Allowances", sql(f"""
            {figures(low=low, everybody=everybody, nothing=nothing, enough=enough)}
            SELECT CASE WHEN {NO_FIGURES} THEN '{NOTHING_YET}' ELSE
              'Companies give employees a monthly allowance to buy their own health insurance. The law calls it enough if the cheapest silver plan near an employee''s home '
              || 'costs them no more than this share of their pay: ' || {limits} || '. '
              || CASE WHEN everybody = 0 THEN '{nobody}, so there is nothing to compare.' WHEN enough = everybody THEN 'This month it is enough for everybody.' WHEN low = 0 THEN 'This month nobody''s allowance is too low.' || {besides}
                   ELSE 'For <b>' || {amount("low")} || '</b> of <b>' || {counted("everybody", "</b> employee", "</b> employees")} || ' it isn''t enough this month.' || {besides} END
              END AS lead, {one_company("allowances")} FROM f"""), 4),
        kpi("Too low this month", "Employees who would have to pay more than the law calls affordable.", sql(f"""
            {figures(low=low, everybody=everybody, nothing=nothing, enough=enough)}
            SELECT CASE WHEN everybody = 0 THEN '–' ELSE {amount("low")} END AS value, low = 0 AS quiet, CASE WHEN low > 0 THEN 'warn' END AS tone, {percent("low", "everybody")} AS share,
              CASE WHEN everybody = 0 THEN '{nobody}.' WHEN enough = everybody THEN 'Everybody gets enough.' WHEN low = 0 THEN trim({besides}) ELSE {percent_text("low", "everybody")} || ' of all employees' || {companies("allowance", "Too low", now)} || '.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("allowances", "Company by company", first="Too low")),
        kpi("Can cost a fine", "The tax office can only fine companies with 50 or more employees, and only for their full-time staff.", sql(f"""
            {figures(fine=fine, everybody=everybody)}
            SELECT CASE WHEN everybody = 0 THEN '–' ELSE {amount("fine")} END AS value, fine = 0 AS quiet, CASE WHEN fine > 0 THEN 'warn' END AS tone,
              CASE WHEN everybody = 0 THEN '{nobody}.' WHEN fine = 0 THEN 'No company with 50 or more employees pays its full-time staff too little.'
                ELSE CASE WHEN fine = 1 THEN 'employee works' ELSE 'employees work' END || ' full-time at a company with 50 or more employees. Start with these.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("allowances", "Company by company", first="Can cost a fine")),
        kpi("Missing on average", "How much more allowance an affected employee would need.", sql(f"""
            {figures(low=low, missing=missing, everybody=everybody)}
            SELECT CASE WHEN everybody = 0 THEN '–' ELSE '$' || {amount("coalesce(missing / nullif(low, 0), 0)")} END AS value, low = 0 AS quiet,
              CASE WHEN everybody = 0 THEN '{nobody}.' WHEN low = 0 THEN 'Nobody''s allowance is too low this month.'
                ELSE 'per month for each of them. To close the gap for everybody: $' || {amount("missing")} || ' a month.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("allowances", "Company by company", first="Missing per month")),
        kpi("Too low from next month", "A forecast with the prices, the pay and the allowances we know today.", sql(f"""
            {figures(low=low, low_next=low_next, next_month=total("allowance", "", following))}
            SELECT CASE WHEN next_month = 0 THEN '–' ELSE {amount("low_next")} END AS value, low_next = 0 AS quiet, CASE WHEN low_next > low THEN 'warn' END AS tone,
              CASE WHEN next_month = 0 THEN 'Nobody is offered insurance next month.' WHEN low_next > low THEN {amount("low_next - low")} || ' more than now, with next month''s prices, pay and allowances.'
                   WHEN low_next = low THEN 'As many as now.' ELSE {amount("low - low_next")} || ' fewer than now, with next month''s prices, pay and allowances.' END AS note
            FROM f WHERE NOT {NO_FIGURES}"""), go("allowances", "Company by company", first="Too low next month")),
        columns("Month by month", "Every employee, on the 1st of each month. The last column is next month: a forecast with what we know today. Somebody for whom we can't tell is left out.", sql(f"""
            SELECT {month("day")} AS "Month", sum(value) FILTER (WHERE item = 'Enough') AS "Enough", sum(value) FILTER (WHERE item = 'Too low') AS "Too low",
              sum(value) FILTER (WHERE item = 'No allowance') AS "No allowance"
            FROM ops.business_figure WHERE topic = 'allowance' AND {COMPANY} GROUP BY day ORDER BY day"""), 14, 10),
        bars("Where it's too low", "The eight states where the largest share of the employees gets too little this month.", sql(f"""
            SELECT coalesce(l.label, state) AS name, 'rose' AS tint, {percent("low", "everybody")} AS share, {percent_text("low", "everybody")} AS label, {amount("low")} || ' of ' || {amount("everybody")} AS note,
              CASE WHEN {ONE_COMPANY} AND row_number() OVER (ORDER BY low / everybody DESC, low DESC) = 1 THEN 'These are all companies together, not only the chosen one.' END AS remark
            FROM (SELECT company AS state, sum(value) FILTER (WHERE item = 'Too low') AS low, sum(value) AS everybody
                  FROM ops.business_figure WHERE topic = 'allowance_state' AND day = {THIS_MONTH} GROUP BY company) t
            {named("state", "state", "l")} WHERE low > 0 ORDER BY low / everybody DESC, low DESC LIMIT 8"""), 10, 10, "No figures to show"),
        table("Company by company", "Click on a company to see only that one, and on a column to sort. Choose at the top which companies come first.", sql(f"""
            SELECT * FROM (SELECT company AS "Company", coalesce(sum(value) FILTER (WHERE topic = 'allowance' AND {now}), 0) AS "Employees",
              coalesce(sum(value) FILTER (WHERE topic = 'allowance' AND item = 'Too low' AND {now}), 0) AS "Too low",
              coalesce(sum(value) FILTER (WHERE topic = 'allowance' AND item = 'No allowance' AND {now}), 0) AS "No allowance",
              round((100 * coalesce(sum(value) FILTER (WHERE topic = 'allowance' AND item = 'Too low' AND {now}), 0)
                / nullif(sum(value) FILTER (WHERE topic = 'allowance' AND {now}), 0))::numeric) AS "Share too low",
              coalesce(sum(value) FILTER (WHERE topic = 'allowance_fine' AND {now}), 0) AS "Can cost a fine",
              round(coalesce(sum(value) FILTER (WHERE topic = 'allowance_missing' AND {now}), 0)::numeric) AS "Missing per month",
              coalesce(sum(value) FILTER (WHERE topic = 'allowance' AND item = 'Too low' AND {following}), 0) AS "Too low next month"
            FROM ops.business_figure WHERE topic IN ('allowance', 'allowance_missing', 'allowance_fine') AND {COMPANY} AND day >= {THIS_MONTH} GROUP BY 1) t
            {first(ALLOWANCE_ORDER, "Employees")}"""), 24, 15, filters=("Company",),
              links={"Company": ("Show only this company", go("allowances", company="${__value.raw:percentencode}"))},
              units={"Share too low": "percent", "Missing per month": DOLLARS}, missing={"Share too low": "–"}, widths={"Company": 260}, empty="No figures to show"),
    ], choices=[
        choice("company", "Company", f"SELECT DISTINCT company FROM ops.business_figure WHERE topic = 'allowance' UNION SELECT 'No companies yet' WHERE {NO_FIGURES} ORDER BY 1", everything=True),
        start_with(ALLOWANCE_ORDER),
    ])  # fmt: skip


# ---------------------------------------------------------------------- Updates
# Every run. The end of a run is written down as a line of its own; a run that is still busy only has its steps so far.
RUNS = """(SELECT id, pipeline, airflow_run_id, status, started_at, duration_s FROM ops.job_run WHERE layer = 'dag'
           UNION ALL
           SELECT max(id), substr(split_part(airflow_run_id, '/', 1), 5), airflow_run_id, 'running', min(started_at), EXTRACT(EPOCH FROM now() - min(started_at))
           FROM ops.job_run s WHERE airflow_run_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ops.job_run e WHERE e.airflow_run_id = s.airflow_run_id AND e.layer = 'dag')
           GROUP BY airflow_run_id HAVING max(coalesce(finished_at, started_at)) > now() - interval '2 hours')"""
# How long a step was at work, in seconds. It does several tables at the same time, and that time counts once.
# A clock that was set back can make a step end before it began: that counts as no time. As a range it would be an error.
BUSY = "(SELECT coalesce(EXTRACT(EPOCH FROM sum(upper(at_work) - lower(at_work))), 0) FROM unnest(range_agg(tstzrange(started_at, CASE WHEN finished_at < started_at THEN started_at ELSE finished_at END))) at_work)"
# Failed steps, and failed runs in which no step could say so
FAILURES = """(SELECT * FROM ops.job_run j WHERE status = 'failed' AND (layer <> 'dag' OR NOT EXISTS (
                 SELECT 1 FROM ops.job_run s WHERE s.airflow_run_id = j.airflow_run_id AND s.status = 'failed' AND s.layer <> 'dag')))"""
# What the programs write is for programmers. The most common messages, in other words.
HOW_MANY = "substring(message FROM '([0-9]+) (records|versions) ')"
# Spark's errors are pages long. The last cause is the real one, and the log in Airflow has the rest.
SPARK_SAYS = r"""regexp_replace(split_part(regexp_replace(message, '^.*(Caused by: |calling o\d+\.\w+\.\s*: )', ''), chr(10), 1), '^([A-Za-z0-9_.]+(Error|Exception): )+', '')"""
WHY_IT_FAILED = f"""CASE WHEN f.layer = 'dag' AND message = 'timed_out' THEN 'It took too long and was stopped.'
    WHEN f.layer = 'dag' THEN 'A step ended before it could write down why. Its log in Airflow says more: click on the name.'
    WHEN message = 'Stopped without a report' THEN 'It was stopped from outside: there was too little memory, or Docker or the laptop was switched off.'
    WHEN message LIKE 'RuntimeError: dbt build failed: %' THEN 'These report checks failed: ' || replace(replace(substr(message, 33), 'assert_', ''), '_', ' ')
    WHEN message LIKE '% records differ. %' THEN {HOW_MANY} || CASE WHEN {HOW_MANY} = '1' THEN ' record' ELSE ' records' END || ' differed from the HR system. The page Accuracy shows the last comparison.'
    WHEN message LIKE '% versions break the history rules. %' THEN {HOW_MANY} || CASE WHEN {HOW_MANY} = '1' THEN ' version' ELSE ' versions' END || ' broke the rules of the history. The page Accuracy shows the last check.'
    WHEN message LIKE 'py4j%' THEN 'Spark stopped with an error: ' || left({SPARK_SAYS}, 300)
    ELSE {sentence("regexp_replace(coalesce(message, ''), '^[A-Za-z.]+(Error|Exception): ', '')")} END"""


def updates() -> dict[str, Any]:
    chosen = "coalesce(p.label, pipeline) = ANY(ARRAY[${what:sqlstring}]::text[])"
    as_chosen = """"Result" = ANY(ARRAY[${result:sqlstring}]::text[])"""
    in_airflow = ("Open in the schedule, with the log", "http://localhost:8080/${__data.fields.run:raw}")
    # The run log has "the update/the run" in one column. What somebody started by hand has no page there.
    run = "coalesce('dags/' || replace({0}airflow_run_id, '/', '/runs/'), 'dags') AS run"
    # A run that found nothing to work on ends at once, and none of its steps is in the run log
    worked = "EXISTS (SELECT 1 FROM ops.job_run w WHERE w.airflow_run_id = {0}.airflow_run_id AND w.layer <> 'dag')"
    changes = "sum(inserts + updates + deletes)"
    written = "sum(rows_inserted + rows_updated + rows_deleted)"
    return dashboard("updates", "Updates", "Is the data fresh?", [
        heading("Updates", sql(f"""
            SELECT CASE WHEN count(*) = 0 THEN 'Nothing has been copied from the HR system yet. That starts with the first load.'
              WHEN {NO_CONTACT} THEN 'The service that copies changes from the HR system was last heard of <b>' || {ago("max(heartbeat_at)")} || '</b>. When it is back, it goes on where it stopped.'
              ELSE 'Every change in the HR system is copied within seconds, and added to the history every hour.' END AS lead FROM ops.capture_status""")),
        kpi("Last sign of life", "The service that watches the HR system reports every few seconds, also when nobody changes anything.", sql(f"""
            SELECT CASE WHEN count(*) = 0 THEN '–' ELSE {sentence(ago("max(heartbeat_at)"))} END AS value, CASE WHEN {NO_CONTACT} THEN 'bad' END AS tone,
              CASE WHEN count(*) = 0 THEN 'The service hasn''t started yet.' WHEN max(last_event_at) IS NULL THEN 'from the HR system. Nobody has changed anything there yet.'
                ELSE 'from the HR system. The newest change there: ' || {ago("max(last_event_at)")} || '.' END AS note FROM ops.capture_status""")),
        kpi("Waiting to be added", "Copied from the HR system, and picked up by the next hourly update.", sql(f"""
            {figures(waiting=f"(SELECT coalesce({changes}, 0) FROM ops.capture_batch b WHERE NOT EXISTS (SELECT 1 FROM ops.loaded_file f WHERE f.path = b.path) AND written_at > now() - interval '30 days')")}
            SELECT CASE WHEN {NEVER_COPIED} THEN '–' ELSE {amount("waiting")} END AS value, CASE WHEN {NEVER_COPIED} THEN 'Nothing has been copied yet.' WHEN NOT EXISTS (SELECT 1 FROM ops.capture_batch) THEN 'No change has come in yet.' WHEN waiting = 0 AND {NO_CONTACT} THEN 'Every change we have copied is in the history. Newer ones come when the copying service is back.' WHEN waiting = 0 THEN 'Every change is in the history.' WHEN waiting = 1 THEN 'change. The next update picks it up.'
              ELSE 'changes. The next update picks them up.' END AS note FROM f""")),
        kpi("Changes in 24 hours", "Records that people added, changed or removed in the HR system in the last 24 hours.", sql(f"""
            SELECT CASE WHEN {NEVER_COPIED} THEN '–' ELSE {amount(f"coalesce({changes}, 0)")} END AS value, coalesce({changes}, 0) = 0 AS quiet,
              CASE WHEN {NEVER_COPIED} THEN 'Nothing has been copied yet.' WHEN coalesce({changes}, 0) = 0 THEN 'Nobody changed anything in the HR system.'
                ELSE {amount("sum(inserts)")} || ' added, ' || {amount("sum(updates)")} || ' changed, ' || {amount("sum(deletes)")} || ' removed.' END AS note
            FROM ops.capture_batch WHERE written_at > now() - interval '24 hours'"""), "#" + "What changes most"),
        kpi("Updates that failed", "In the last 24 hours. The steps after a failed one don't run, and the next update continues where this one stopped.", sql("""
            WITH f AS (SELECT count(*) FILTER (WHERE layer = 'dag' AND status = 'failed') AS runs, count(*) FILTER (WHERE layer <> 'dag' AND status = 'failed') AS steps, count(*) FILTER (WHERE layer = 'dag') AS everything
                       FROM ops.job_run WHERE finished_at > now() - interval '24 hours')
            SELECT runs AS value, CASE WHEN runs > 0 THEN 'bad' END AS tone, runs + steps = 0 AS quiet,
              CASE WHEN runs > 0 THEN 'of ' || everything || ' in the last 24 hours. The list below says why.'
                   WHEN steps = 1 THEN 'in the last 24 hours. But 1 single step did, and the list below says why.'
                   WHEN steps > 1 THEN 'in the last 24 hours. But ' || steps || ' single steps did, and the list below says why.'
                   WHEN everything = 0 THEN 'Nothing ran in the last 24 hours.' ELSE 'of ' || everything || ' in the last 24 hours.' END AS note
            FROM f"""), "#" + "What went wrong"),
        lines("What changed in the HR system", "Records that people added, changed or removed there.", [
            sql(f"""SELECT $__timeGroup(written_at, $__interval, 0) AS time, sum({column}) AS "{name}" FROM ops.capture_batch
                    WHERE $__timeFilter(written_at) GROUP BY 1 ORDER BY 1""", "time_series", ref)
            for ref, column, name in (("A", "inserts", "Added"), ("B", "updates", "Changed"), ("C", "deletes", "Removed"))], "locale", width=14, height=10, stacked_bars=True, at_least="30m",
              empty="No changes were copied in this period"),
        bars("What changes most", "In the period chosen above.", sql(f"""
            SELECT coalesce(l.label, table_name) AS name, {percent(changes, f"max({changes}) OVER ()")} AS share, {amount(changes)} AS label
            FROM ops.capture_batch {named("table", "table_name", "l")} WHERE $__timeFilter(written_at) GROUP BY 1 HAVING {changes} > 0 ORDER BY {changes} DESC LIMIT 7"""),
             10, 10, "No changes were copied in this period"),
        table("Latest updates", "One line per update, the newest first. \"Records\" counts each record once, where it comes in. When everything is copied again, that is all of them, also those that stayed the same. The list below has what every step wrote. Click on the name to see the run in Airflow.", sql(f"""
            SELECT * FROM (SELECT r.started_at AS "Started", coalesce(l.label, r.pipeline) AS "What",
              CASE WHEN r.status = 'success' AND (NOT {worked.format("r")} OR coalesce(s.changed, 0) = 0 AND r.pipeline IN ('hr_history', 'plan_feed', 'recommendations')) THEN 'Nothing new' ELSE {result("r.status")} END AS "Result",
              {duration("r.duration_s")} AS "Took", {duration("u.seconds")} AS "Usually takes",
              CASE WHEN r.pipeline IN ('hr_history', 'plan_feed', 'recommendations', 'load_history') THEN coalesce(s.changed, 0) END AS "Records", {run.format("r.")}
            FROM {RUNS} r {named("pipeline", "r.pipeline", "l")}
            LEFT JOIN (SELECT pipeline, percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_s) AS seconds FROM ops.job_run e
                       WHERE layer = 'dag' AND finished_at > now() - interval '30 days' AND {worked.format("e")} GROUP BY pipeline) u USING (pipeline)
            LEFT JOIN LATERAL (SELECT sum(rows_inserted + rows_updated + rows_deleted) AS changed FROM ops.job_run j
                               WHERE j.airflow_run_id = r.airflow_run_id AND (j.layer = 'bronze' OR j.table_name = 'plan_recommendations' AND j.layer = 'gold')) s ON true
            WHERE $__timeFilter(r.started_at)) t
            WHERE "What" = ANY(ARRAY[${{what:sqlstring}}]::text[]) AND {as_chosen} ORDER BY "Started" DESC LIMIT 200"""), 24, 15,
              links={"What": in_airflow}, hide=("run",), empty="No update to show", missing={"Records": "–", "Usually takes": "–"}, durations=("Took", "Usually takes"),
              units={"Started": WHEN, "Records": "locale"}, words=("Result",), widths={"What": 250}, at_least={"Started": 115, "Result": 100, "Took": 100, "Usually takes": 110, "Records": 100}, short_titles=True),
        table("Step by step", "What every step did the last time. Each step takes the result of the one before. It can write far more records than came in: an insurer sends a few lines of prices for a plan, and we make one price for each age and region from them.", sql(f"""
            SELECT "What", "Step", "Result", "Finished", {duration("seconds")} AS "Took", "Records written" FROM (SELECT coalesce(p.label, pipeline) AS "What", coalesce(s.label, layer) AS "Step",
              CASE WHEN bool_or(status = 'failed') THEN 'Failed' WHEN bool_and(status = 'skipped') THEN 'Nothing new' ELSE 'Done' END AS "Result",
              max(finished_at) AS "Finished", {BUSY} AS seconds, {written} AS "Records written", p.sort_order AS first, s.sort_order AS second
            FROM (SELECT DISTINCT ON (pipeline, layer, table_name) * FROM ops.job_run WHERE finished_at IS NOT NULL AND layer <> 'dag'
                  ORDER BY pipeline, layer, table_name, id DESC) j
            {named("pipeline", "pipeline", "p")} {named("step", "layer", "s")} WHERE {chosen}
            GROUP BY 1, 2, p.sort_order, s.sort_order) t WHERE {as_chosen} ORDER BY first, second"""), 24, 15,
              units={"Finished": WHEN, "Records written": "locale"}, durations=("Took",), words=("Result",), widths={"What": 190, "Step": 190}, at_least={"Result": 100, "Finished": 115, "Took": 100, "Records written": 115}, short_titles=True, empty="No step to show"),
        table("What went wrong", "Steps that failed in the chosen period. Most of them succeed when they are tried again: then the last column says yes.", sql(f"""
            SELECT finished_at AS "When", coalesce(p.label, pipeline) AS "What", coalesce(s.label, layer) AS "Step", CASE WHEN f.layer = 'dag' THEN '' ELSE coalesce(t.label, {sentence("replace(regexp_replace(table_name, '^.*[.](mrt_|snp_)?', ''), '_', ' ')")}) END AS "Data",
              {WHY_IT_FAILED} AS "Why", CASE WHEN EXISTS (SELECT 1 FROM ops.job_run n WHERE n.pipeline = f.pipeline AND n.layer = f.layer AND n.table_name = f.table_name
                AND n.id > f.id AND n.status IN ('success', 'skipped')) THEN 'Yes' ELSE 'Not yet' END AS "Solved?", {run.format("")}
            FROM {FAILURES} f {named("pipeline", "pipeline", "p")} {named("step", "layer", "s")} LEFT JOIN ops.label t ON t.kind IN ('table', 'check') AND t.name IN (table_name, split_part(table_name, '.', 2))
            WHERE $__timeFilter(started_at) AND {chosen} ORDER BY f.id DESC LIMIT 100"""), 24, 9,
              links={"What": in_airflow}, hide=("run",), wrap=("Step", "Data", "Why"), words=("Solved?",),
              units={"When": WHEN}, widths={"When": 110, "What": 165, "Step": 125, "Data": 150, "Solved?": 85}, at_least={"Why": 215}, empty="Nothing went wrong in this period"),
    ], choices=[
        choice("what", "What", "SELECT label FROM ops.label WHERE kind = 'pipeline' GROUP BY label ORDER BY min(sort_order)", everything=True),
        choice("result", "Result", "SELECT unnest(ARRAY['Done', 'Nothing new', 'Running', 'Failed'])", everything=True),
    ], period="now-24h")  # fmt: skip


# ---------------------------------------------------------------------- Accuracy
def accuracy() -> dict[str, Any]:
    compared = f"(SELECT * FROM {LAST_CHECKS} x WHERE check_name = 'source_vs_gold')"
    # The jobs write down why they refused a record, and an example as {'plan_id': '1', '_source_file': 'plan_feed/a/b.csv'}
    reason = r"""CASE WHEN reason = 'different lines for the same key' THEN 'lines that contradict each other'
                     WHEN reason ~ '^\w+: a value that doesn''t fit' THEN 'a value we can''t read. We left it empty: ' || replace(split_part(reason, ':', 1), '_', ' ')
                     WHEN reason LIKE 'TRUNCATE%' THEN 'somebody emptied the whole table at once. See docs/runbook.md, Resync'
                     WHEN reason LIKE 'The log has no complete old rows%' THEN 'the HR database didn''t say what the record was before. See docs/runbook.md, Resync'
                     ELSE reason END"""
    example = "translate(coalesce(example, ''), '{}''\"', '')"
    for name, word in (
        ("_source_file: plan_feed/", "file: "),
        ("plan_id:", "plan:"),
        ("rating_area_id:", "area:"),
        ("onboarding_period_id:", "enrollment:"),
    ):
        example = f"replace({example}, '{name}', '{word}')"
    # "Got 18 results, configured to fail if >10", in other words
    allowed = r"""CASE WHEN message ~ 'if (!=|>) ?0$' THEN 'Not one is allowed.' WHEN message ~ 'if > ?\d+$' THEN 'Up to ' || substring(message FROM '\d+$') || ' are allowed.'
                       ELSE coalesce(message, '') END"""
    return dashboard("accuracy", "Accuracy", "Can I trust the numbers?", [
        heading("Accuracy", sql(f"""
            SELECT CASE WHEN count(*) = 0 THEN 'Our copy hasn''t been compared with the HR system yet. The first load does that at its end, and after that it happens every morning.'
              WHEN sum(failed_count) = 0 THEN 'Our copy is right. The last comparison was <b>' || {ago("max(checked_at)")} || '</b>. It covered all <b>' || {amount("sum(checked_count)")}
                || '</b> records, column by column, and every one of them equals the HR system.'
              ELSE '<b>' || {counted("sum(failed_count)", "</b> record differs", "</b> records differ")} || ' from the HR system. The list below says where.' END AS lead FROM {compared} c""")),
        kpi("Records that differ", "Must be 0. A change that is still on its way isn't counted.", sql(f"""
            SELECT CASE WHEN count(*) = 0 THEN '–' ELSE {amount("sum(failed_count)")} END AS value, CASE WHEN sum(failed_count) > 0 THEN 'bad' END AS tone,
              CASE WHEN count(*) = 0 THEN 'Not compared yet.' ELSE 'of ' || {amount("sum(checked_count)")} || ' compared with the HR system.' END AS note FROM {compared} c"""), "#" + "Does our copy equal the HR system?"),
        kpi("Mistakes in the history", "At any moment there is exactly one true version of a record: no gaps, no overlaps.", sql(f"""
            SELECT CASE WHEN count(*) = 0 THEN '–' ELSE {amount("sum(failed_count)")} END AS value, CASE WHEN sum(failed_count) > 0 THEN 'bad' END AS tone,
              CASE WHEN count(*) = 0 THEN 'Not checked yet.' ELSE 'in ' || {amount("sum(checked_count)")} || ' versions of ' || {amount("sum((details->>'records')::bigint)")} || ' records.' END AS note
            FROM {LAST_CHECKS} c WHERE check_name = 'scd2_valid'"""), "#" + "How much history do we keep?"),
        kpi("Report checks passed", "Rules both reports have to obey. If one fails, the reports keep their content from before.", sql(f"""
            WITH f AS (SELECT count(*) AS everything, count(*) FILTER (WHERE status = 'pass') AS passed, count(*) FILTER (WHERE status IN ('fail', 'error', 'runtime error')) AS failed, count(*) FILTER (WHERE status = 'warn') AS warned, max(run_at) AS at
                       FROM ops.dbt_result WHERE resource_type IN ('test', 'unit_test') AND invocation_id = {LAST_BUILD})
            SELECT CASE WHEN everything = 0 THEN '–' WHEN passed = everything THEN 'All ' || everything ELSE passed || ' of ' || everything END AS value, CASE WHEN failed > 0 THEN 'bad' WHEN warned > 0 THEN 'warn' END AS tone,
              failed + warned = 0 AS quiet, {percent("passed", "everything")} AS share, CASE WHEN everything = 0 THEN 'The reports haven''t been built yet.' ELSE 'in the last build, ' || {ago("at")} || '.' END
                || CASE WHEN failed + warned = 0 THEN '' WHEN failed = 0 THEN ' ' || {counted("warned", "warning", "warnings")} || ', nothing was stopped.' ELSE ' The list below says which ones.' END AS note
            FROM f"""), "#" + "Report checks that failed"),
        kpi("Records we refused", "Refused on purpose, because something in them can't be right. In the last 30 days. Employees our ranking couldn't advise aren't counted here, but they are in the list below.", sql(f"""
            WITH f AS (SELECT coalesce(sum(row_count), 0) AS refused, coalesce(sum(row_count) FILTER (WHERE pipeline = 'hr_history'), 0) AS hr
                       FROM ops.rejected_rows WHERE pipeline <> 'recommendations' AND recorded_at > now() - interval '30 days')
            SELECT CASE WHEN {NOTHING_CAME} THEN '–' ELSE {amount("refused")} END AS value, refused = 0 AS quiet, CASE WHEN {NOTHING_CAME} THEN 'Nothing has come in yet.' WHEN refused = 0 THEN 'Everything we got in the last 30 days could be used.'
              ELSE 'in 30 days, each with a reason. ' || CASE WHEN hr = 0 THEN 'All came from the insurers, who have to correct them.' WHEN hr = refused THEN 'All came from the HR system.'
                ELSE {amount("refused - hr")} || ' came from the insurers, ' || {amount("hr")} || ' from the HR system.' END END AS note
            FROM f"""), "#" + "What we refused, and why"),
        table("Does our copy equal the HR system?", "Every row and every column, once a day. Only the moment of the last save is left out: saving a record without changing it isn't a change.", sql(f"""
            SELECT coalesce(l.label, table_name) AS "What", CASE WHEN passed THEN 'Equal' ELSE 'Different' END AS "Result", checked_count AS "Compared",
              failed_count AS "Different", skipped_count AS "On the way"
            FROM {compared} c {named("table", "table_name", "l")} ORDER BY passed, l.sort_order"""), 12, 15,
              units={"Compared": "locale"}, words=("Result",), filters=("What",), widths={"Result": 70, "Compared": 84, "Different": 80, "On the way": 88}, at_least={"What": 150}, short_titles=True,
              empty="The first load makes the first comparison. After that it runs every morning."),
        table("How much history do we keep?", "Every change makes a new version, so we can say what was true on any day.", sql(f"""
            SELECT coalesce(l.label, table_name) AS "What", (details->>'records')::bigint AS "Records", checked_count AS "Versions",
              round(checked_count::numeric / nullif((details->>'records')::bigint, 0), 1) AS "Per record",
              (details->>'records')::bigint - (details->>'active')::bigint AS "Removed"
            FROM {LAST_CHECKS} c {named("table", "table_name", "l")} WHERE check_name = 'scd2_valid' ORDER BY checked_count DESC"""), 12, 15,
              units={"Records": "locale", "Versions": "locale", "Removed": "locale"}, filters=("What",), missing={"Per record": "–"}, at_least={"What": 150},
              widths={"Records": 74, "Versions": 76, "Per record": 88, "Removed": 80}, decimals={"Per record": 1}, short_titles=True, empty="No history yet"),
        states("What we check", "Each line is a promise. The state says whether it holds.", sql(f"""
            SELECT coalesce(l.label, check_name) AS name, l.explanation, CASE WHEN bool_and(passed) THEN 'True' ELSE 'Not true' END AS state,
              CASE WHEN bool_and(passed) THEN '' ELSE 'bad' END AS tone, 'Checked ' || {ago("max(checked_at)")} AS detail
            FROM {LAST_CHECKS} c {named("check", "check_name", "l")} GROUP BY 1, 2, l.sort_order ORDER BY l.sort_order"""), 24, 10, "Nothing has been checked yet", two=True),
        table("What we refused, and why", "Records from the insurers and from the HR system that we couldn't use, with one example each, so that whoever sent them can correct them. Our ranking: enrollments it couldn't make a list of plans for.", sql(f"""
            SELECT recorded_at AS "When", CASE pipeline WHEN 'plan_feed' THEN 'Insurers' WHEN 'hr_history' THEN 'HR system' WHEN 'recommendations' THEN 'Our ranking' ELSE pipeline END AS "From", coalesce(l.label, table_name) AS "What", {sentence(reason)} AS "Why",
              row_count AS "Records", {example} AS "Example"
            FROM ops.rejected_rows {named("table", "table_name", "l")} ORDER BY id DESC LIMIT 100"""), 24, 9,
              units={"When": WHEN, "Records": "locale"}, widths={"When": 110, "From": 90, "What": 180, "Records": 80}, at_least={"Why": 190, "Example": 190}, wrap=("Why", "Example"), empty="Nothing was refused"),
        table("Report checks that failed", "In the last 7 days, each rule once: when it was last broken, and by how many rows. The last column says whether the same check has passed since then.", sql(rf"""
            SELECT run_at AS "When", {sentence("replace(regexp_replace(name, '^assert_', ''), '_', ' ')")} AS "Rule", CASE WHEN status = 'warn' THEN 'Warning' ELSE 'Failed' END AS "Result",
              coalesce(failures, 0) AS "Rows", {allowed} AS "How many are allowed",
              CASE WHEN EXISTS (SELECT 1 FROM ops.dbt_result n WHERE n.node_id = r.node_id AND n.id > r.id AND n.status IN ('pass', 'success')) THEN 'Yes'
                WHEN NOT EXISTS (SELECT 1 FROM ops.dbt_result n WHERE n.node_id = r.node_id AND n.invocation_id = {LAST_BUILD}) THEN 'No longer checked' ELSE 'Not yet' END AS "Solved?"
            FROM (SELECT DISTINCT ON (node_id, status = 'warn') * FROM ops.dbt_result WHERE status IN ('fail', 'error', 'warn', 'runtime error') AND run_at > now() - interval '7 days'
                  ORDER BY node_id, status = 'warn', id DESC) r ORDER BY id DESC"""), 24, 8,
              words=("Result", "Solved?"), wrap=("Rule", "How many are allowed"), units={"When": WHEN, "Rows": "locale"}, widths={"When": 110, "Result": 90, "Rows": 70, "Solved?": 140},
              at_least={"Rule": 220, "How many are allowed": 180}, empty="No report check failed in the last 7 days"),
    ])  # fmt: skip


# ---------------------------------------------------------------------- System
def system() -> dict[str, Any]:
    trino = "trino_execution_name_QueryManager"
    waiting = "max(airflow_pool_queued_slots_spark) + max(airflow_pool_scheduled_slots_spark)"
    backlog = "max(pg_replication_slots_pg_wal_lsn_diff)"
    free, room = ("min(minio_cluster_capacity_usable_free_bytes)", "min(minio_cluster_capacity_usable_total_bytes)")  # fmt: skip
    # The metrics of Airflow come from a helper that also answers when Airflow is down. Its heartbeat tells the truth.
    beating = "(sum(increase(airflow_scheduler_heartbeat[2m])) or vector(0)) > bool 0"
    # A helper can answer (up) while the database behind it doesn't (pg_up). The worst answer counts.
    services = f'min by (job) ({{__name__=~"up|pg_up|probe_success", job!="Scheduler"}}) or label_replace({beating}, "job", "Scheduler", "", "")'

    def label(name: str, figure: str) -> str:
        """The figure as a text in a label. A card shows one line of an answer, so a second figure has to come that way."""
        return f'count_values("{name}", {figure})'

    # 1 if every service answers, otherwise 0, and with it how many do and how many there are
    answering = f"""(sum({services}) == bool count({services})) * on() group_right()
                    ({label("up", f"sum({services})")} * on() group_left(whole) {label("whole", f"count({services})")})"""
    space = f"round({free} / 1e9) * on() group_right() {label('share', f'floor(100 * {free} / {room})')}"
    # Is it there right now? A period in the past would show a service as missing that nobody watched back then.
    right_now = {"timeFrom": "5m", "hideTimeOverride": True}
    return dashboard("system", "System", "Does the machine cope?", [
        heading("System", sql("""
            SELECT 'Everything runs on this one computer. Only one heavy job may work at a time, so the others wait for their turn.' AS lead""")),
        measured("Services that answer", "Each one is asked every 15 seconds whether it is there.", " ".join(answering.split()),
                 "{{#if Value}}All {{whole}}{{else}}{{up}} of {{whole}}{{/if}}", "{{#if Value}}right now.{{else}}right now. The list below says which one is missing.{{/if}}",
                 "#" + "Services", tone="{{#unless Value}}bad{{/unless}}") | right_now,
        measured("Room for more data", "On Docker's own disk, where all data is. The disk of the laptop can be full earlier, so look there too.",
                 space, "{{Value}} GB", "free, which is {{share}}% of the disk.", "#" + "Storage used") | right_now,
        measured("Time spent on heavy jobs", "In the chosen period. Near 100% the updates would no longer be finished in time.",
                 "round(100 * avg_over_time(max(airflow_pool_running_slots_spark)[$__range:1m]))", "{{Value}}%", "of the measured time. In the rest there was room for more.", "#" + "Heavy jobs", meter=True),
        measured("Kept for us by the HR system", "Changes we haven't copied yet. An alert comes at 500 MB.", f"ceil({backlog} / 1e6)",
                 "{{Value}} MB", "of changes that we haven't copied yet. An alert comes at 500 MB.", "#" + "Changes the HR system keeps for us") | right_now,
        html("Services", "Each one is asked every 15 seconds whether it is there.", prom(services, table=True), """
            <ul class="lh-list two">{{#each data}}<li><strong>{{job}}</strong><div class="lh-side">
            {{#if (eq Value 1)}}<span class="lh-pill">Running</span>{{else}}<span class="lh-pill bad">No answer</span>{{/if}}</div></li>{{/each}}</ul>""", 12, 8) | right_now,
        lines("Heavy jobs", "One at a time, so the laptop stays usable.", [
            prom("max(airflow_pool_running_slots_spark)", "Running", "A"), prom(waiting, "Waiting", "B")], height=8, room_for=4),
        lines("Storage used", "All files and tables. It drops after the weekly clean-up.", [prom("max(minio_cluster_usage_total_bytes)", "Used")], "decbytes", 8, legend=False),
        lines("Changes the HR system keeps for us", "Grows while our copying service is down, and drops as soon as it is back. At the dashed line, 500 MB, an alert comes. At 5 GB the HR database throws the oldest changes away, and we have to copy everything again.",
              [prom(backlog, "Waiting")], "decbytes", 8, legend=False, limit=500_000_000),
        lines("Questions answered per minute", "By the query engine, for reports, checks and people.", [
            # "Completed" is every question that came to an end, also the ones that failed
            prom(f"clamp_min(sum(rate({trino}_CompletedQueries[5m])) - sum(rate({trino}_FailedQueries[5m])), 0) * 60", "Answered", "A"),
            prom(f"sum(rate({trino}_FailedQueries[5m])) * 60", "Failed", "B")], width=8),
        bars("What takes longest", "Average time per step of the regular updates in the chosen period. The first load only counts as long as there is little else.", sql(f"""
            WITH ran AS (SELECT pipeline, layer, airflow_run_id, airflow_run_id LIKE 'dag_load_history%' AS in_first, {BUSY} AS seconds
                         FROM ops.job_run WHERE layer <> 'dag' AND finished_at IS NOT NULL AND $__timeFilter(started_at) GROUP BY 1, 2, 3),
              known AS (SELECT count(DISTINCT pipeline || layer) FILTER (WHERE NOT in_first) < 5 AS little, bool_or(in_first) AS loaded FROM ran)
            SELECT name, {percent("seconds", "max(seconds) OVER ()")} AS share, split_part({duration("seconds")}, '|', 2) AS label,
              CASE WHEN little AND loaded AND row_number() OVER (ORDER BY seconds DESC) = 1 THEN 'Few updates have run yet, so the first load counts too.' END AS remark
            FROM (SELECT coalesce(p.label, pipeline) || ': ' || lower(left(coalesce(s.label, layer), 1)) || substr(coalesce(s.label, layer), 2) AS name, avg(seconds) AS seconds, little, loaded
                  FROM ran CROSS JOIN known {named("pipeline", "pipeline", "p")} {named("step", "layer", "s")}
                  WHERE little OR NOT in_first GROUP BY 1, little, loaded) u ORDER BY seconds DESC LIMIT 7"""), 12, 11, "Nothing ran in this period"),
        lines("Size of the databases", "The big tables aren't in here; they are in the file storage.", [
            prom(f"max(pg_database_size_bytes{{datname='{name}'}})", label, ref)
            for ref, name, label in (("A", "hr_app", "HR system"), ("B", "airflow", "Scheduler"), ("C", "ops", "Platform log"), ("D", "iceberg_catalog", "List of tables"))],
              "decbytes", 12, 11),
    ], period="now-24h")  # fmt: skip


DASHBOARDS = {
    "overview": overview, "enrollment": enrollment, "allowances": allowances,
    "updates": updates, "accuracy": accuracy, "system": system,
}  # fmt: skip
