# Bugs that changed the numbers

## Part-time pay carried into full-time months

Three employees switched to full-time work. The report kept using their earlier part-time pay, which made the allowance look too low in 16 employee-months. I changed the income calculation to start at the switch to full-time employment. The regression test is `ut_income_the_law_looks_at`. I also checked the result with separate SQL across all 90,434 rows.

## Pricing after a move

A join on the current employee record applies the latest address to every month. I use the version valid on the first of each month instead. The [walkthrough](walkthrough.md) shows how to check the county and premium before and after a move.

## An incomplete plan delivery

Replacing the catalog with a partial delivery can drop valid plans from recommendations. I validate incoming files together and keep the previous catalog available if the delivery fails. The [plan feed rules](../src/sources/plan_feed/README.md) explain what causes a rejection.

See [known limits](decisions.md#known-limits) for cases that still need care.
