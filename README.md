# ICHRA Affordability Tracker

**Did the employer offer enough to make health coverage affordable each month?** I built this project to answer that question even after an employee moves, changes pay or switches jobs within the company.

https://github.com/user-attachments/assets/009afe3b-3794-4f8d-a2d2-c945d24d7cba

**2:56 walkthrough** · [Video (MP4)](https://github.com/Siddharth8509/ichra-affordability-tracker/raw/refs/heads/main/docs/walkthrough.mp4) · [Transcript](docs/transcript.txt) · [Captions](docs/walkthrough.srt)

**00:00** How an employer helps pay for coverage and why a move can change the affordability calculation.

**00:54** Follow Dennis across two Georgia counties and see how I checked the results.

**01:52** How the pipelines preserve history, rank plans and feed six Grafana dashboards.

**A move on August 7 could make an August report wrong by $55.01.** I built a pipeline that reconstructs the facts for each month, then checked all 90,434 employee-month rows against a separate SQL calculation.

## Why I built this

Imagine you run a chain of stores across the US. Your employees live in different counties and states. The group plan that includes a cashier’s family doctor in one town might leave a store manager hundreds of miles away with few local options. Adding more plans gives employees more choice, but it also gives your benefits team more prices and provider networks to compare each year.

One option is to set a budget and let employees choose their own coverage. That creates a reporting problem. **How can you tell whether the amount you offered was enough for a particular employee in a particular month?** If someone moves in August, today’s address might give you the wrong answer for July.

I built a data pipeline that keeps the history needed to answer that question. It lets me trace a monthly result back to the employee’s address, pay, local plan prices and employer allowance.

## How an ICHRA works

**ICHRA** stands for **Individual Coverage Health Reimbursement Arrangement**. The employee chooses qualifying coverage, shows proof of coverage and submits eligible expenses. The employer reimburses those expenses up to the amount the arrangement allows. [HealthCare.gov explains the arrangement and eligibility rules](https://www.healthcare.gov/small-businesses/learn-more/individual-coverage-hra/).

Suppose an employer offers $420 a month toward premiums. An employee chooses a plan that costs $500 a month and gets the full $420 reimbursed. That leaves **$80 a month** for coverage, even in a month when they never see a doctor.

The **premium** is the price of keeping the policy active. A [copay](https://www.healthcare.gov/glossary/co-payment/) is a fixed charge for a covered service, such as $25 for a doctor’s visit. A **deductible** is what you pay before the plan starts sharing certain costs. With **coinsurance**, your share is a percentage of the allowed cost.

That gives the project three different questions to answer.

* **What did the employee choose?** The enrollment report tracks the selected plan, its premium and the status of the enrollment.
* **Which plans might cost the household least over a year?** The recommendation pipeline considers both premiums and expected costs of care. A plan with a higher premium can work out cheaper for a household that expects frequent visits.
* **Was the employer’s offer affordable?** The monthly report uses the same pricing rule regardless of which plan the employee picked. Even an employee who declined coverage can have an offer to evaluate.

## Which price goes into the report?

Employees can choose different plans. To evaluate the employer’s offer on a consistent basis, I use the **lowest cost silver plan (LCSP)**. Silver is a category of Marketplace coverage. Even when someone covers a family, I price coverage for **the employee alone**.

I start with the Marketplace silver plans on sale that month. I match the plan year, rating age at plan start, ZIP code and county. A ZIP code can cross county lines, so a ZIP alone can lead to the wrong price. Then I select the lowest premium.

I subtract the **employee-only monthly allowance** for that person’s class and age band from the premium, with a minimum result of zero. I call the result the **benchmark share**. In the $500 example, if the local silver benchmark costs $473.50, the report shows **$53.50** even though the employee spends **$80** on their chosen policy.

I compare that share with a limit based on pay and the applicable year’s affordability percentage. If the share exceeds the limit, the report flags the offer. If a price or allowance is missing, the report explains what is missing so the team can investigate.

The project uses home location and its own pay rules. Actual employer reporting can use other permitted methods, including a worksite location safe harbor. [IRS instructions for Form 1095-C, lines 15 and 17](https://www.irs.gov/instructions/i109495c)

## What happens when someone moves?

![A move from DeKalb to Cherokee County raises the employee-only benchmark share from $53.50 to $108.51 with the same $420 allowance.](docs/images/ichra-preview.png)

Dennis is a fictional employee in Georgia. He moved from DeKalb County to Cherokee County on August 7. My report uses the address on the first day of each month, so his new ZIP code first affects September. His employer kept the same allowance.

* **August 2026, DeKalb County.** The local silver premium was $473.50. After the $420 allowance, the benchmark share was **$53.50**.
* **September 2026, Cherokee County.** The premium was $528.51. With the same allowance, the share rose to **$108.51**.

If I used the HR app’s current address to rebuild August, I would overstate the benchmark share by **$55.01**. Keeping the earlier address lets me reproduce August even after Dennis moves again.

[Trace the move in four SQL queries](docs/walkthrough.md) · [Read the reporting rules](docs/dbt-reports.md)

## Why keep monthly records?

An employer’s benefits team may need to explain a flag, correct a pay change or reconstruct an old offer after the year ends. The IRS also asks applicable large employers for information about coverage offers by month. These employers file Forms 1094-C and 1095-C **annually**. [IRS employer reporting overview](https://www.irs.gov/affordable-care-act/employers/information-reporting-by-applicable-large-employers)

My report gives the team one row per employee per month to investigate. It does not prepare or submit tax forms.


## Scope

I use synthetic records for 150 employers and 10,000 employees. The project runs locally in Docker. Alongside the monthly affordability report, it tracks enrollment and recommends five plans per household.

![Grafana overview of enrollment, plan choices and data freshness](docs/images/overview.png)

## How it works

1. **Keep the history.** A capture service reads changes from PostgreSQL and saves them in MinIO. PySpark writes dated versions to Iceberg so I can look up an employee’s address and pay at a point in time.
2. **Rank plans.** I check incoming plan and price files together. If a delivery is incomplete, the previous catalog stays available. Spark estimates annual costs and sends the top five plans for each household back to PostgreSQL.
3. **Build reports.** I use dbt and Trino to report enrollment and check affordability by employee and month. Seven Airflow workflows handle loading, updates, checks and maintenance.

[Follow one employee with four SQL queries](docs/walkthrough.md) · [Explore the architecture](docs/architecture.md)

## What the dashboards show

The enrollment dashboard shows how many people chose a plan and how many picked a recommendation. The Updates dashboard shows failed runs and the steps that caused them. In one local snapshot, **all nine runs across seven Airflow workflows succeeded**. I use the dashboard to check whether the workflows ran and separate SQL checks to verify the numbers they produced.

I generate the six dashboard definitions in Python. Grafana reads job logs and business totals through a read-only PostgreSQL account. The HR workflow runs hourly, Grafana refreshes every minute and Prometheus collects service metrics every 15 seconds. [Monitoring and alert rules](docs/monitoring.md)

## What I learned

A report can have the right number of rows and still be wrong. My initial calculation carried part-time pay into full-time months. That produced **16 false flags for three employees**. I fixed the pay rule and checked all **90,434 employee-months** against a separate SQL calculation.

I also timed a local update. After I triggered the workflow manually, **1,272 changes reached the reports in 4 minutes 15 seconds**. A repeat run left all rows unchanged. Scheduled runs also include the wait until the next cycle.

[Testing notes](docs/status.md) · [Bugs and fixes](docs/review-findings.md) · [GitHub Actions](https://github.com/Siddharth8509/ichra-affordability-tracker/actions)

## Run locally

I use Windows with Docker Desktop, at least 12 GB of memory available to Docker and 30 GB of free disk space. The first run downloads images and public geographic data. Open PowerShell in the cloned repository.

```powershell
.\run.cmd up
.\run.cmd load-history
.\run.cmd status
```

Run `load-history` only for the initial load. The first build and load can take an hour or more. Open [Grafana](http://localhost:3000) for dashboards or [Airflow](http://localhost:8080) for workflow runs. Each uses the admin account with a separate password generated locally during setup.

Use `.\run.cmd down` to stop services and keep the data. Next time, run `.\run.cmd up`.

## Limits

I use fictional records. Some health and contact fields remain readable in the storage layers. The calculations illustrate how I modeled the sample data and need review before any real benefits decisions. The [AWS design](docs/aws-and-vm.md) is a proposal. I tested the local Docker setup.

## Technical notes

- [HR history and replay](docs/pipeline-history.md)
- [Plan validation and ranking](docs/pipeline-recommendations.md)
- [dbt reports](docs/dbt-reports.md) and [data dictionary](docs/data-dictionary.md)
- [Monitoring](docs/monitoring.md) and [troubleshooting](docs/runbook.md)
- [Design decisions and limitations](docs/decisions.md)
