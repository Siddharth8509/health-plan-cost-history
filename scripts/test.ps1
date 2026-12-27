<#
.SYNOPSIS
  Runs the tests:  .\run.cmd test [scripts | database | unit | dags | dbt | dashboards | integration | restore | all]

  scripts       run.ps1 and the other scripts, with a pretended Docker (20 seconds)
  database      an existing run log gets new tables and columns, in a Postgres of its own (5 seconds)
  unit          formatting, types, dashboards, dbt rules, unit and Spark tests. Needs no running platform (1 to 2 minutes)
  dags          every DAG loads and is wired correctly (10 seconds)
  dbt           builds both reports with all their tests, on the running platform (1 minute)
  dashboards    asks the running Grafana every question on every page, and checks every alert (10 seconds)
  integration   the whole chain on a small platform of its own, next to the real one (about half an hour)
  restore       makes a backup of that small platform, deletes it, puts it back and compares everything (about 10 minutes)
  Without a name: all of them except integration and restore.

  They run at the same time. Only unit, integration and restore run one after the other: each needs 4 GB of memory for
  Spark. What a part prints is shown when it fails.
#>
param(
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)][ValidateSet('scripts', 'database', 'unit', 'dags', 'dbt', 'dashboards', 'integration', 'restore', 'all')]
    [string[]]$Parts = @('scripts', 'database', 'unit', 'dags', 'dbt', 'dashboards')
)
Set-Location (Split-Path $PSScriptRoot)
if ($Parts -contains 'all') { $Parts = 'scripts', 'database', 'unit', 'dags', 'dbt', 'dashboards', 'integration', 'restore' }

$compose = 'docker compose --profile dev --profile jobs'
$script = 'powershell -NoProfile -ExecutionPolicy Bypass -File scripts\'
$commands = @{
    scripts     = "${script}test-scripts.ps1"
    database    = "$compose run --rm -T database-tests"
    unit        = "$compose run --rm -T dev bash scripts/check.sh"
    dags        = "$compose run --rm -T dag-tests"
    dbt         = "$compose run --rm -T --no-deps dbt-job build"
    dashboards  = "$compose run --rm -T --no-deps tools-job tools.dashboards.live"
    integration = "${script}integration.ps1"
    restore     = "${script}test-restore.ps1"
}
$waitsFor = @{ integration = 'unit'; restore = 'unit', 'integration' }
$images = @{ unit = 'dev'; dags = 'dag-tests'; dbt = 'dbt-job'; dashboards = 'tools-job' }

# First the images, all in one go. Docker's builder sometimes loses a shared layer then, and a second try works.
$needed = @($Parts | ForEach-Object { $images[$_] } | Where-Object { $_ })
foreach ($try in 1..3) {
    if (-not $needed) { break }
    docker compose --profile dev --profile jobs build --quiet @needed
    if ($LASTEXITCODE -eq 0) { break }
    if ($try -eq 3) { throw 'The images could not be built, so nothing was tested.' }
}

$folder = Join-Path ([IO.Path]::GetTempPath()) "lakehouse-tests-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory $folder | Out-Null
$waiting = @($Parts | Select-Object -Unique)
$running = @{}
$failed = @()
Write-Host "Running: $($waiting -join ', '). What fails is shown here ..."
try {
    while ($waiting -or $running.Count) {
        foreach ($part in $waiting) {
            if ($waitsFor[$part] | Where-Object { ($waiting + $running.Keys) -contains $_ }) { continue }
            $program = Start-Process cmd -ArgumentList '/c', "$($commands[$part]) > `"$folder\$part.log`" 2>&1" -WorkingDirectory $PWD -NoNewWindow -PassThru
            $null = $program.Handle  # without this, Windows PowerShell forgets the exit code
            $running[$part] = $program
        }
        $waiting = @($waiting | Where-Object { -not $running.ContainsKey($_) })
        Start-Sleep -Milliseconds 300
        foreach ($part in @($running.Keys | Where-Object { $running[$_].HasExited })) {
            $program = $running[$part]
            $running.Remove($part)
            $line = '{0,-12} {1,5:N0} s' -f $part, ($program.ExitTime - $program.StartTime).TotalSeconds
            $passed = (Select-String '(\d+) passed' "$folder\$part.log" | ForEach-Object { [int]$_.Matches[0].Groups[1].Value } | Measure-Object -Sum).Sum
            if ($passed) { $line += "   $passed passed" }
            if ($part -eq 'integration') {
                # Kept until the next time: it lists what every test took, and half an hour is long to do again for that.
                New-Item -ItemType Directory -Force data\test | Out-Null
                Copy-Item "$folder\$part.log" data\test\integration.log
                $line += '   log: data\test\integration.log'
            }
            # No number of passed tests means that none ran, and that is no success.
            if ($program.ExitCode -eq 0 -and ($passed -or $part -notin 'unit', 'dags', 'integration')) { Write-Host "PASS  $line" -ForegroundColor Green; continue }
            $failed += $part
            Write-Host "FAIL  $line   This is what it said:" -ForegroundColor Red
            Get-Content "$folder\$part.log" -Encoding UTF8 | ForEach-Object { Write-Host "      $_" }
        }
    }
}
finally {
    # After Ctrl+C something may still run. Its log can't be removed then, and that doesn't matter.
    Remove-Item $folder -Recurse -Force -Confirm:$false -ErrorAction SilentlyContinue
}
if ($failed) { throw "Failed: $($failed -join ', '). The reason is above." }
