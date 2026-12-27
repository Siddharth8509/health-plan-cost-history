<#
.SYNOPSIS
  The integration tests: the real jobs on a real but small platform, next to the one you use.

    .\run.cmd test integration

  Starts Postgres, storage and the catalog as project "benefits-lakehouse-test", with their own network and volumes
  and no open ports. Loads 90 employees, runs the tests and removes everything again. Your data is not touched.

  The images are built first, so that a change in the database schema or in a package is tested as well. The test
  platform's database and catalog have names of their own; the ones your platform runs on stay as they are.
  The test data is made again when its generator has changed since.

  -Keep   leaves the test platform running, to look around after a failure. The next run starts clean anyway.
#>
param([switch]$Keep)
Set-Location (Split-Path $PSScriptRoot)
$compose = '--project-name', 'benefits-lakehouse-test', '-f', 'docker-compose.yml', '-f', 'docker/integration/compose.yml', '--profile', 'integration'
$services = 'source-db', 'platform-db', 'minio', 'catalog'

function Stop-IfFailed([string]$What) {
    if ($LASTEXITCODE -ne 0) { Write-Host "$What failed, so nothing was tested." -ForegroundColor Red; exit 1 }
}
function Test-DataIsOld {
    # The generator, its settings, and the lists of tables and columns it takes from src
    $workbooks = 'data/test/excel/hr_app.xlsx', 'data/test/excel/plan_feed.xlsx'
    if ((Test-Path $workbooks) -contains $false) { return $true }
    $sources = Get-ChildItem tools/data_generator, config, src/sources/hr/tables.py, src/sources/plan_feed/schema.py -Recurse -File -Exclude *.pyc
    $changed = ($sources | Measure-Object LastWriteTimeUtc -Maximum).Maximum
    $changed -gt (Get-Item $workbooks | Measure-Object LastWriteTimeUtc -Minimum).Minimum
}
function Remove-TestPlatform { docker compose @compose down --volumes --remove-orphans --timeout 2 }

docker compose --profile dev build --quiet dev
Stop-IfFailed 'Building the image for the tests'
docker compose @compose build --quiet source-db catalog
Stop-IfFailed 'Building the test platform'
if (Test-DataIsOld) {
    # With the files as they are on disk. The image has a copy of them, which may be older.
    $code = 'src', 'tools', 'config' | ForEach-Object { '-v', "${PWD}/${_}:/app/${_}:ro" }
    New-Item -ItemType Directory -Force data/test | Out-Null
    $user = if ($IsLinux) { '--user', "$(id -u):$(id -g)" } else { @() }  # there, only the owner may write in the folder
    docker compose --profile jobs run --rm -T --no-deps @user @code tools-job tools.data_generator --config test.yaml --out data/test
    Stop-IfFailed 'Making the test data'
}
Remove-TestPlatform  # whatever an interrupted run left behind
docker compose @compose up -d --wait @services
$result = $LASTEXITCODE
if ($result -eq 0) {
    docker compose @compose run --rm -T --no-deps integration-tests
    $result = $LASTEXITCODE
}
if ($Keep) { Write-Host "Still running. Remove it with: docker compose -p benefits-lakehouse-test down --volumes" }
else { Remove-TestPlatform }
exit $result
