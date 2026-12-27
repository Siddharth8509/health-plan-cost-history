# Follow one employee through the lakehouse

After the [first load](../README.md#run-locally), run these read-only commands in PowerShell from the project folder. Dennis is a fictional employee in Georgia.

## 1. Check the current address

The HR app keeps the latest ZIP code. I use the same synthetic employee ID throughout this example.

```powershell
docker compose exec -T source-db psql -U hr_admin -d hr_app -c "SELECT first_name, state, zip_code, salary FROM app.employee WHERE id = 'f6308723-77e6-4506-9f0a-4e9f199041e9'"
```

## 2. Find the earlier address

Look for the change in ZIP code in August. Later rows also record a raise and a change in marital status. The earlier versions remain available in Iceberg.

```powershell
docker compose exec -T trino trino --output-format ALIGNED --execute "SELECT zip_code, state, salary, _valid_from, _valid_to, _is_active FROM lakehouse.silver.employee WHERE id = 'f6308723-77e6-4506-9f0a-4e9f199041e9' ORDER BY _change_seq"
```

## 3. Compare monthly premiums

The report uses the address on the first of each month. In the sample run, the benchmark share for Dennis was $53.50 in August and $108.51 in September. His allowance stayed at $420. The difference came from moving from DeKalb County to Cherokee County.

```powershell
docker compose exec -T trino trino --output-format ALIGNED --execute "SELECT month, county_name AS county, silver_plan_premium AS premium, monthly_allowance AS allowance, employee_pays AS benchmark_share, most_the_employee_may_pay AS pay_limit, affordability FROM lakehouse.reports.mrt_affordability_report WHERE employee_id = 'f6308723-77e6-4506-9f0a-4e9f199041e9' ORDER BY month"
```

The price in this query is for one person. I match the ZIP code and county together, restrict the search to silver plans available on the Marketplace that month and apply the employee-only allowance. The benchmark share cannot fall below zero. If there is no matching plan, check the affordability status before interpreting the amount.

## 4. Check the recommendations

Each choice date has a separate list. Sorting by date and rank lets me see which five plans the application offered at each point in time.

```powershell
docker compose exec -T trino trino --output-format ALIGNED --execute "SELECT r.choice_date, r.rank, m.metal_level, m.issuer_name, r.monthly_premium_after_allowance AS pays, r.expected_yearly_cost AS year_cost FROM lakehouse.gold.plan_recommendations r JOIN lakehouse.gold.medical_plans m ON m.plan_id = r.plan_id AND m.plan_year = r.plan_year WHERE r.employee_id = 'f6308723-77e6-4506-9f0a-4e9f199041e9' ORDER BY 1, 2"
```
