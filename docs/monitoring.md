# Monitoring

Six pages in Grafana answer six questions, in words a person uses. Thirteen alerts send an email when an answer is bad. This document says
what each of them means, where the figures come from, and how to change them.

Open http://localhost:3000. The user is `admin`; the password is `GRAFANA_ADMIN_PASSWORD` in `.env`.

![The page Overview](images/overview.png)

## The pages

| Page | Question | Look here when |
|---|---|---|
| **Overview** | Is everything all right? | you start your day |
| **Enrollment** | Who chose what, and what does it cost? | you want to know which companies need a reminder, or whether people follow our advice |
| **Allowances** | Do companies pay enough? | you advise a company, or want to see what next month brings |
| **Updates** | Is the data fresh? | a figure looks old, or an update failed |
| **Accuracy** | Can I trust the numbers? | somebody doubts a figure |
| **System** | Does the machine cope? | everything is slow, or a service doesn't answer |

The sentence below the title sums up the page. It is worked out from the data each time, also when nothing is loaded yet or the first load
is still running.

![The page Enrollment](images/enrollment.png)

### What you can do on a page

| You want to | Do this |
|---|---|
| know what a figure means | Point at the "i" next to the title of the card |
| see the details behind a figure | Click on the card. If it has an arrow, it leads to the list with the details |
| see one company only | Click on its name in a table, or choose it at the top. "Show all companies" next to the title brings the others back |
| have the important companies first | Choose at the top what the table should "Start with", for example "Need a call" |
| sort a table | Click on the title of a column. A second click turns the order around |
| search in a table | Click on the funnel next to the title of a column. It stays dark while the search is on |
| see another period (Updates and System) | Choose it at the top right, or drag across a chart |
| see a chart or a table bigger | Point at the card and click on the two arrows. "Back to the whole page" or the Esc key brings you back |
| have the figures in Excel | Point at the card and click on the arrow that points down. You get all rows for the choices at the top, not only the page of the table you see. A search with the funnel doesn't count |
| close something that opened | Esc |

The plan year and the company you choose stay chosen when you go to another page. You can also send somebody the address: it contains your
choices. A page refreshes itself every minute, and you stay where you are.

The line above the links at the bottom left is the short answer about the alerts: "No alerts", or for example "2 things need attention".
Click on it to come to the card "Needs attention" on the page Overview. It says what is wrong, what to do and since when, and leads to the
card that shows it. "Urgent" means act now. "Look soon" can wait a little.

## The alerts

They arrive in a mailbox on this computer: http://localhost:8025. Nothing is sent to the internet. Each email says what is wrong and what to
do, and links to the page Overview. Another email comes when it is solved. An alert waits a little on purpose: a restart, or a laptop that
wakes up, is no reason for an email.

| Alert | Comes when | The email comes after | First thing to do |
|---|---|---|---|
| An update failed | the last run of an update ended in an error | 2 minutes | Updates, "What went wrong": the column "Why" says it |
| Data is getting old | HR data is older than 2 hours, or anything else older than 26 hours | 15 minutes more | See whether the laptop slept, or the schedule is paused in Airflow |
| HR changes are not coming in | the copying service gave no sign of life for 5 minutes | 8 minutes in all | `.\run.cmd logs capture` |
| The HR database is filling up | it keeps more than 500 MB of changes that we haven't copied, for 5 minutes | 6 minutes | The same. See below |
| There is a mistake in the history | a record has two true versions at once, or a time without any | 2 minutes | [runbook.md](runbook.md), rebuild the history |
| Our numbers are not right | a check on the page Accuracy failed, for example because a record differs from the HR system | 2 minutes | The skill `reconcile-mismatch` finds the step that went wrong |
| A column in the HR database changed | the HR database has a column we don't know, or one we know is gone | 2 minutes | [runbook.md](runbook.md), the section with the same name. The updates go on, but a report may miss something |
| A report check failed | a rule for the reports is broken. The reports keep their content from before | 2 minutes | Accuracy, "Report checks that failed" |
| Updates have stopped | one of the two parts of Airflow that start updates gave no sign of life | 5 to 6 minutes | `docker compose up -d` |
| A service does not answer | a service has been away for 2 minutes | 3 minutes | `.\run.cmd status`, then its log |
| Far more records than usual were refused | more than 100 records of one table in 24 hours, and more than five times as many as on a usual day | 2 minutes | Accuracy, "What we refused, and why". Often the sender writes something in another way than before |
| We can't check everything | the platform database or the measurements gave no answer for 2 minutes | 3 minutes | Is there an email about a service too? Start with that one. If not: `.\run.cmd status` |
| The storage is nearly full | less than a tenth of the storage for our files is free, for 5 minutes | 6 minutes | Remove what nobody needs from Docker's disk, then start `dag_iceberg_maintenance` in Airflow |

**When a question gets no answer,** an alert stays as it was: one that is on stays on, and one that is off stays off. Only "We can't check
everything" goes on, because until then nobody hears of new problems. If only one alert gets no answer, because its question has a mistake,
no email comes. The page Overview shows "Unknown" next to it, and `.\run.cmd test dashboards` names it.

**The HR database is filling up: what can happen.** It keeps every change until we have copied it. At 5 GB it throws the oldest changes away,
to protect the HR system. The HR system goes on working, but we have lost changes and must copy everything again: [runbook.md](runbook.md),
"Resync". So there is time, but not for days.

**Prove that they work:** `.\run.cmd drill start` breaks three things on purpose, `.\run.cmd drill status` shows what the alerts say, and
`.\run.cmd drill recover` repairs everything.

The address and the text of the emails are in `monitoring/grafana/provisioning/alerting/contact.yml`.

**What has no alert.** Nobody watches Grafana itself, the mailbox and `docker-proxy`. When Grafana is down, there is no email at all. "Room for more
data" on the page System is about Docker's own disk. The disk of the laptop can be full earlier, and nothing here sees that.

## Where the figures come from

```text
every job   ──► ops.job_run, data_check, rejected_rows, …  ──┐
capture     ──► ops.capture_status, capture_batch          ──┤
dbt         ──► reports.mrt_business_figures ──► ops.business_figure ──┼──► Postgres ──► Grafana (user "reader": may only read)
names       ──► ops.label                                  ──┘
services    ──► Prometheus (every 15 seconds) ──────────────────────────────► Grafana
```

- **What happened** (runs, rows, errors, checks) is in ordinary tables, so you can also ask it with SQL.
- **Business figures** are totals. dbt works them out after every build, tests that they add up, and copies them. They contain no names of
  people and no other personal data, and Grafana has no access to the reports themselves.
- **Names in words** are in `ops.label`: tables, updates, steps, checks and states. A test fails when a job writes a name that isn't there.
- **Measurements** such as storage and "is it there" come from Prometheus: http://localhost:9090.

## Changing a page

The JSON files in `monitoring/grafana/dashboards` are written by a program. Never edit them.

1. Change `tools/dashboards/pages.py`. One function is one page; `blocks.py` has the kinds of cards.
2. Write the files: `docker compose --profile dev run --rm dev python3 -m tools.dashboards`. Grafana shows them within 30 seconds.
3. Ask the running Grafana every question: `.\run.cmd test dashboards`. Grafana shows a wrong query as an empty card and says nothing, so
   this finds what you would overlook.
4. Look at it in a browser. No program sees that a sentence is wrong or that something jumps. The list is below.

| Kind of card | For |
|---|---|
| `kpi` | one figure with a sentence that says what it means |
| `measured` | the same, for a figure from Prometheus |
| `states` | a list with a state on the right |
| `bars`, `split_bars` | comparing things that have a name |
| `columns` | things per month or week |
| `lines` | measurements over time, if wanted with the limit of an alert |
| `table` | looking something up |

**Rules.** A title is a question or a thing people know, never the name of a table or a job. A figure comes with a sentence. A thing has
the same colour on every page. Red, amber and green mean bad, careful and good, never "the third line", and always come with a word.

**A sentence has to be true every day.** Think of nothing, one and many; of a company without figures; of a platform where nothing is loaded
yet. Never say "all good" when nobody has looked: say "Not checked yet". `counted()` and `percent_text()` in `blocks.py` help with this.

### Look at it in a browser

Do this after a change, and after an update of Grafana. It takes ten minutes.

1. Open all six pages in a normal window, a narrow one and one as small as a phone. Nothing may be cut off, and you can scroll to the end.
2. **Point at everything: cards, the "i", bars, lines, rows. Nothing may move, and nothing may cover what you point at.** The light on the
   card, a darker row and a small arrow are the only things that change.
3. Open every choice and close it with Esc. Press Esc once more: the menu on the left has to stay.
4. On Enrollment choose the older plan year, then a small company. Read every sentence.
5. Enlarge a chart and a table. Go back with the button, with Esc, and with the browser's own Back button.
6. Download a table and compare its first rows with the page.
7. Go through a page with the Tab key only. You always have to see where you are.

### A new alert

It goes into `monitoring/grafana/provisioning/alerting/rules.yml`. Give it a summary and a description a tired person understands. Link it to
the card that explains it, with the title of the card behind the number: `__panelId__: "0"  # What went wrong`. The program from step 2 fills
in the right number, now and whenever cards move. Add the alert to `EXPLAINED_BY` in `tests/tools/unit/test_dashboards.py`, to the table
above and to the runbook.

**See it fire once before you trust it.** An alert on a measurement that doesn't exist never fires and never complains;
`.\run.cmd test dashboards` finds those.

## The look

Grafana is the normal open-source version with three additions, all in `docker/grafana/`:

| Part | What it does |
|---|---|
| `theme/theme.css` | the glass cards, fonts and colours, and the layout on narrow windows |
| `theme/theme.js` | the menu on the left, the list under "Needs attention", the links between cards, the buttons to enlarge and download, Esc, and the light that follows the pointer |
| Business Text (a Grafana plugin, Apache 2.0) | shows figures, lists and bars as HTML |

They only work on addresses with `?kiosk`. "Open full Grafana" leaves it out, and shows the same page in Grafana's own look, for
example to see a query. To try something quickly, edit the style sheet in the browser's developer tools first. Then build it:
`docker compose build grafana`, and `docker compose up -d grafana`.

After an update of Grafana, go through the list above. The two files rely on names inside Grafana that may change. What no longer matches
falls back to the normal look, and the figures keep working.

Fonts: Geist and Newsreader (SIL Open Font License). Icons: Lucide (ISC). Their licence texts are next to the files.
