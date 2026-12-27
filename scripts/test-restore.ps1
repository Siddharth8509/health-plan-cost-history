<#
.SYNOPSIS
  Proves that a backup can be put back:  .\run.cmd test restore

  On the small platform of the integration tests, so your data is not touched. Loads it, makes a backup, deletes the
  whole platform, puts the backup back and compares every table and file. Then it takes a new full copy of the HR
  database, as run.cmd restore does, and loads one more change.
#>
Set-Location (Split-Path $PSScriptRoot)
$ErrorActionPreference = 'Stop'
$settings = @{  # Docker Compose reads these, so backup.ps1 works on the test platform as well
    COMPOSE_PROJECT_NAME = 'benefits-lakehouse-test'
    COMPOSE_FILE         = 'docker-compose.yml', 'docker/integration/compose.yml' -join [IO.Path]::PathSeparator
    COMPOSE_PROFILES     = 'integration'
}
$old = @{}
$services = 'source-db', 'platform-db', 'minio', 'catalog'

function Invoke-Docker {
    $ErrorActionPreference = 'Continue'
    docker @args
    if ($LASTEXITCODE -ne 0) { $ErrorActionPreference = 'Stop'; throw "docker $args failed with exit code $LASTEXITCODE" }
}
function Invoke-Step([string]$Step) {
    Write-Host "$(Get-Date -Format HH:mm:ss)  $Step"
    Invoke-Docker compose run --rm -T --no-deps integration-tests python3 -m restore_check $Step
}
function Get-Contents { @(Invoke-Step contents) -like '= *' }
function Assert-Same {
    $different = @(Compare-Object $before (Get-Contents))
    if ($different) { $different | Select-Object -First 20 | Out-Host; throw "$($different.Count) lines differ from before the backup: see above." }
    Write-Host "All $($before.Count) tables and files are as they were." -ForegroundColor Green
}
function Remove-TestPlatform {
    # This deletes data, so it names the platform itself and doesn't count on the settings above.
    Invoke-Docker compose --project-name benefits-lakehouse-test -f docker-compose.yml -f docker/integration/compose.yml --profile integration down --volumes --remove-orphans --timeout 2
}

$backup = $null
try {
    foreach ($name in $settings.Keys) { $old[$name] = [Environment]::GetEnvironmentVariable($name); Set-Item "env:$name" $settings[$name] }
    if (-not (Test-Path data/test/excel/hr_app.xlsx)) { throw 'There is no test data yet. It is made by: .\run.cmd test integration' }
    Invoke-Docker compose build --quiet @services
    Remove-TestPlatform
    Invoke-Docker compose up -d --wait @services
    Invoke-Step load
    $before = Get-Contents
    if (-not $before) { throw 'The test platform has nothing in it, so this would prove nothing.' }
    $known = @(Get-ChildItem backups -Directory -ErrorAction SilentlyContinue).Name
    & "$PSScriptRoot\backup.ps1" save
    $backup = Get-ChildItem backups -Directory | Where-Object Name -NotIn $known
    Write-Host 'Deleting the whole platform ...'
    Remove-TestPlatform
    & "$PSScriptRoot\backup.ps1" restore $backup.Name -Force
    Invoke-Docker compose up -d --wait @services
    Assert-Same
    Write-Host 'Putting it back once more, now over a platform that is running and has a place in the change log ...'
    Invoke-Step go_on
    & "$PSScriptRoot\backup.ps1" restore $backup.Name -Force
    Invoke-Docker compose up -d --wait @services
    Assert-Same
}
finally {
    try { Remove-TestPlatform }
    finally {
        foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name]) }
        if ($backup) { Remove-Item "backups/$($backup.Name)" -Recurse -Force -Confirm:$false }
    }
}
Write-Host 'A backup can be put back, on an empty platform and over an existing one.' -ForegroundColor Green
