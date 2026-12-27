# What I tested

I used generated employee and plan data for all the tests. The numbers below come from my December 2026 local runs. GitHub runs a separate [set of checks](https://github.com/Siddharth8509/ichra-affordability-tracker/actions).

| Check | Result |
| --- | --- |
| Local update | I triggered the HR workflow manually after 1,272 changes. Files arrived in 12 seconds, gold tables updated in 1 minute 51 seconds and reports finished in 4 minutes 15 seconds. |
| Repeat run | No rows changed. |
| Affordability | A separate SQL calculation agreed on all 90,434 employee-months after the [income fix](review-findings.md). |
| Recovery | I tested interrupted jobs and incomplete deliveries on a smaller integration dataset. |

## What I haven't verified

I triggered the daily jobs manually or through upstream changes. I haven't verified all three daily timer schedules. I only tested a full restore on the smaller test platform. The [AWS notes](aws-and-vm.md) describe a possible deployment.

These reports illustrate data engineering techniques. The assumptions about plan pricing, health savings accounts and affordability need independent review before real use.

[Design limits](decisions.md#known-limits) · [Troubleshooting](runbook.md)
