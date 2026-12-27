<#
.SYNOPSIS
  A fire drill for the monitoring: breaks three things on purpose, and repairs them again.

    .\run.cmd drill start     break them
    .\run.cmd drill status    what the alerts say now
    .\run.cmd drill recover   repair them

  What is broken                                   What should notice it, and when the email comes
  1. One name in gold.employee is changed          "Our numbers are not right", "An update failed" (2 minutes after the comparison)
  2. The capture service is stopped                "HR changes are not coming in" (after about 8 minutes)
  3. The Airflow scheduler is stopped              "Updates have stopped" (after about 6 minutes)
  An alert waits on purpose: a restart, or a laptop that wakes up, is no reason for an email.
#>
param([Parameter(Position = 0)][ValidateSet('start', 'status', 'recover')][string]$Action = 'status')
$ErrorActionPreference = 'Stop'
$run = Join-Path (Split-Path $PSScriptRoot) 'run.ps1'

function Invoke-Trino([string]$Sql) {
    $ErrorActionPreference = 'Continue'  # its warnings go to stderr
    docker compose exec -T trino trino --output-format TSV --execute $Sql 2>$null
    if ($LASTEXITCODE -ne 0) { throw "Trino could not run: $Sql" }
}

function Show-Alerts {
    # Grafana's own answer, asked from inside its container, so no password is shown or typed.
    $ErrorActionPreference = 'Continue'
    $ask = 'curl -s -u "admin:$GF_SECURITY_ADMIN_PASSWORD" http://localhost:3000/api/prometheus/grafana/api/v1/rules'
    $answer = docker compose exec -T grafana sh -c $ask | ConvertFrom-Json
    $answer.data.groups.rules | Sort-Object state, name |
        Format-Table @{ n = 'Alert'; e = { $_.name } }, @{ n = 'State'; e = { @{ inactive = 'OK'; pending = 'about to fire'; firing = 'FIRING' }[$_.state] } }
}

function Start-Comparison([string]$Expected) {
    try { & $run run dag_data_quality; $state = 'success' } catch { $state = 'failed' }
    if ($state -ne $Expected) { throw "The comparison finished as '$state', but should have finished as '$Expected'." }
}

switch ($Action) {
    'start' {
        Write-Host '1. Changing one name in gold.employee, behind the pipeline''s back ...'
        $id = (Invoke-Trino 'SELECT min(id) FROM lakehouse.gold.employee').Trim('"')
        Invoke-Trino "UPDATE lakehouse.gold.employee SET last_name = 'Changed by the drill' WHERE id = '$id'" | Out-Null
        Write-Host "   Employee $id. The daily comparison has to find it:"
        Start-Comparison 'failed'
        Write-Host '   Found.' -ForegroundColor Green
        Write-Host '2. Stopping change capture, and making changes it can''t see ...'
        docker compose stop capture
        & $run activity 50
        Write-Host '3. Stopping the Airflow scheduler ...'
        docker compose stop airflow-scheduler
        Write-Host "`nWatch Grafana (http://localhost:3000) and the mailbox (http://localhost:8025) for the next 10 minutes."
        Write-Host 'Then repair everything with: .\run.cmd drill recover'
    }
    'status' { Show-Alerts }
    'recover' {
        Write-Host '1. Starting the scheduler and capture. Capture reads what it missed ...'
        docker compose start airflow-scheduler capture
        Write-Host '2. Repairing gold.employee from silver ...'
        docker compose --profile jobs run --rm --no-deps spark-job src/sources/hr/job_gold_hr.py --rebuild employee
        if ($LASTEXITCODE -ne 0) { throw 'The repair failed.' }
        Write-Host '3. Comparing again. This also loads the changes made while capture was away ...'
        Start-Comparison 'success'
        Write-Host 'Everything is equal again. The alerts end within a few minutes: .\run.cmd drill status' -ForegroundColor Green
    }
}
