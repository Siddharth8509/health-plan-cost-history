<#
.SYNOPSIS
  One entry point for the whole project. Run it from the project folder:  .\run.cmd <command>

.DESCRIPTION
  up             Build what changed and start the platform. Creates .env with random passwords the first time.
  down           Stop the platform. Data is kept. Like up, it waits for no job: it says which one runs, and -Force stops it.
  status         Show what is running, the web addresses and the latest result of every pipeline step.
  data           Build the Excel workbooks (same data every time).
  load-history   Load the workbooks and replay the timeline from October 2025 to December 2026.
  run <dag>      Start one Airflow DAG now and wait for it.  Example: .\run.cmd run dag_hr_history
  test [part]    Run the tests.  Parts: scripts, database, unit, dags, dbt, dashboards, integration, restore, all.
                 Without a part: all but integration and restore, which take long.
  activity [n]   Make n realistic changes in the HR application (default 300). With --seed 7: the same choices again.
  drill start    Break things on purpose, to prove the alerts work.
  drill status   What the alerts say now.
  drill recover  Repair everything the drill broke.
  resync         Take a new full copy of the HR database, after capture lost its place.
  backup         Copy all data into a new folder under backups. What writes is stopped for a minute. .env isn't in it: keep that apart.
  restore <name> Put a backup back. It replaces everything the platform has now. Always asks first, also with -Force.
  sql            Open a SQL prompt on the lakehouse.
  logs <name>    Follow the log of one service.  Example: .\run.cmd logs capture
  save-images    Keep local copies of all downloaded images, in case one disappears from Docker Hub.
  reset          Delete ALL data of this project and start clean. Always asks first, also with -Force.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$Command = 'help',
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @(),
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Invoke-Native {
    # Runs a program and stops the script if it fails. It has no parameters of its own on purpose: with them,
    # PowerShell would keep -d and -v for itself (-Debug, -Verbose) instead of passing them on.
    $program, $arguments = $args
    # Programs also write normal messages to stderr. Windows PowerShell would treat those as errors when redirected.
    $ErrorActionPreference = 'Continue'
    & $program @arguments
    if ($LASTEXITCODE -ne 0) {
        $ErrorActionPreference = 'Stop'
        throw "$program $($arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

function New-Secret([int]$Bytes = 24) {
    $buffer = New-Object byte[] $Bytes
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buffer)
    [Convert]::ToBase64String($buffer).Replace('+', '-').Replace('/', '_')
}

function Initialize-Env {
    if (Test-Path .env) { return }
    # Databases keep the passwords of their first start, and PII_HASH_KEY decides the codes of personal numbers.
    if ((docker volume ls -q) -match '^benefits-lakehouse_(source|platform)-db$') {
        throw 'The file .env is missing, but the databases of an earlier start still exist. New passwords would not open them. ' +
            'Put the old .env back into this folder. If the data may be deleted: .\run.cmd reset'
    }
    $lines = foreach ($line in Get-Content .env.example) {
        if ($line -match '^([A-Z_]+)=$') {
            $name = $Matches[1]
            # A Fernet key must be exactly 32 bytes with padding. The rest avoid '=' so they are safe in URLs.
            if ($name -eq 'AIRFLOW_FERNET_KEY') { "$name=$(New-Secret 32)" } else { "$name=$((New-Secret).TrimEnd('='))" }
        }
        else { $line }
    }
    [IO.File]::WriteAllLines((Join-Path $PSScriptRoot '.env'), $lines)
    Write-Host 'Created .env with new random passwords.' -ForegroundColor Green
}

function Assert-Docker {
    # Otherwise Windows PowerShell stops at Docker's own error text, and nobody sees the sentence below.
    $ErrorActionPreference = 'Continue'
    $memory = docker info --format '{{.MemTotal}}' 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop is not running. Start it, wait until it is ready, and try again.' }
    if ([long]$memory -lt 11.5GB) {
        Write-Warning ('Docker may use {0:N0} GB of memory. The services need 6 GB and a job up to 5 GB more, so jobs may be killed. ' -f ($memory / 1GB) +
            'Give it 12 GB: Docker Desktop, Settings, Resources, or the file .wslconfig.')
    }
}

function Invoke-Tools { Invoke-Native docker compose --profile jobs run --rm --no-deps tools-job @args }

function Invoke-Airflow { Invoke-Native docker compose exec -T airflow-scheduler airflow @args }

function Get-CodeVersion {
    # Goes into the images, and from there into the run log: which code made this number? The last commit that changed the
    # code, because a new image restarts capture and Airflow, and a change in a document is no reason for that.
    $ErrorActionPreference = 'Continue'
    if (-not (Test-Path .git) -or -not (Get-Command git -ErrorAction SilentlyContinue)) { return 'unknown' }
    $code = 'src', 'dbt', 'tools', 'config', 'docker', 'docker-compose.yml', 'pyproject.toml', 'uv.lock'
    $commit = git log -1 --format=%h -- $code 2>$null
    if (-not $commit) { return 'unknown' }
    if (git status --porcelain -- $code 2>$null) { "$commit+changes" } else { "$commit" }
}

function Get-ImageDate {
    # When our own images were last built. Nothing if one of them is missing.
    $ErrorActionPreference = 'Continue'
    $own = @(docker compose --profile jobs config --images | Where-Object { $_ -like 'benefits-lakehouse/*' } | Sort-Object -Unique)
    $made = @(docker image inspect --format '{{.Created}}' $own 2>$null)
    if ($own -and $made.Count -eq $own.Count) {
        $last = ($made | Sort-Object)[-1].Substring(0, 19)
        [DateTime]::SpecifyKind([DateTime]::ParseExact($last, 's', $null), 'Utc').ToLocalTime().ToString('yyyy-MM-dd HH:mm')
    }
}

function Build-Images {
    $env:CODE_VERSION = Get-CodeVersion
    $have = Get-ImageDate
    if (-not $have) {
        Write-Host 'Now Docker downloads and builds everything, several GB. Depending on your internet that can take half an hour or more, and nothing is shown meanwhile.'
    }
    # Docker's builder sometimes loses a shared layer when several images are built at once. A second try works.
    foreach ($try in 1..3) {
        try { Invoke-Native docker compose --profile jobs build --quiet; return }
        catch { if ($try -lt 3) { Write-Host 'The build stopped, trying again.' -ForegroundColor Yellow } }
    }
    # A build asks the internet for the newest state of what it starts from, also when nothing has changed.
    if (-not $have) { throw 'The images could not be built; the reason is above. The first start needs the internet.' }
    Write-Warning "The images could not be built; the reason is above. Without internet that is normal. The platform starts with the images of $have. Changes since then are not in them."
}

function Assert-PortsFree {
    # Docker's own message names neither the service nor the file. What runs already has its port, so this looks at the rest.
    $ErrorActionPreference = 'Continue'
    $ours = @(docker compose ps --services --status running --status restarting --status paused)
    $everywhere = [Net.IPAddress]::Any, [Net.IPAddress]::IPv6Any, [Net.IPAddress]::Loopback
    $used = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Address -in $everywhere } | ForEach-Object { $_.Port }
    $taken = foreach ($line in Get-Content docker-compose.yml) {
        if ($line -match '^  (\S+):$') { $service = $Matches[1] }
        if ($line -notmatch '^ +ports:' -or $service -in $ours) { continue }
        [regex]::Matches($line, '127\.0\.0\.1:(\d+):') | Where-Object { [int]$_.Groups[1].Value -in $used } |
            ForEach-Object { "$($_.Groups[1].Value) ($service)" }
    }
    if ($taken) {
        throw "Another program on this computer already uses port $($taken -join ', port '). Stop that program. Or give the service in " +
            'brackets another port: the first number after 127.0.0.1 at "ports:" in docker-compose.yml.'
    }
}

function Assert-NoJobs([switch]$StopThem) {
    # Airflow starts its jobs next to the platform, so Docker Compose neither sees nor stops them. After a new start
    # Airflow doesn't know them either, and would start a second copy of a job that may need 5 GB.
    $ErrorActionPreference = 'Continue'
    $jobs = @(docker ps --filter label=benefits-lakehouse.job --format '{{.ID}} {{.Label `benefits-lakehouse.job`}}, {{.Status}}')
    if (-not $jobs) { return }
    $names = ($jobs -replace '^\S+ ') -join '; '
    if (-not $StopThem) {
        throw "A job is running ($names). Wait until it has finished: .\run.cmd status. " +
            'Or stop it with -Force: nothing is lost, the next run goes on where it stopped.'
    }
    Write-Host "Stopping the job that is running ($names) ..." -ForegroundColor Yellow
    foreach ($job in $jobs) { docker stop ($job -split ' ')[0] | Out-Null }
}

function Start-Services {
    try { Invoke-Native docker compose up -d --wait @args }
    catch { throw 'The platform did not start completely. Docker names the service above. What does it say itself? .\run.cmd logs <name of the service>' }
}

function Start-Platform {
    Assert-Docker
    Assert-NoJobs -StopThem:$Force
    Initialize-Env
    # Check the code before every commit. Whoever only wants to look at the platform may not have git.
    if ((Test-Path .git) -and (Get-Command git -ErrorAction SilentlyContinue)) { git config core.hooksPath .githooks }
    Assert-PortsFree
    Build-Images
    Assert-NoJobs -StopThem:$Force  # building takes a while, so look again
    # First the database with its new tables and columns, and the names people read on the dashboards. New code needs them
    # from its first second. A new database makes them itself, and counts as healthy only after that.
    Start-Services platform-db
    try { Invoke-Native docker compose exec -T platform-db bash /docker-entrypoint-initdb.d/sql/update.sh }
    catch { throw 'The database of the run log could not be updated; the reason is above. So nothing else was started or renewed.' }
    Start-Services --remove-orphans
    Show-Status
}

function Invoke-Resync {
    Invoke-Native docker compose stop capture
    Invoke-Tools src.sources.hr.capture.resync
    Invoke-Native docker compose start capture
    Start-Dag dag_hr_history
}

function Get-Running { $ErrorActionPreference = 'Continue'; docker compose ps --services --status running }

function Show-Status {
    docker compose ps --format 'table {{.Service}}\t{{.Status}}'
    Write-Host @'

  Dashboards   http://localhost:3000   user admin, password GRAFANA_ADMIN_PASSWORD in .env
  Schedule     http://localhost:8080   user admin, password AIRFLOW_ADMIN_PASSWORD in .env
  Files        http://localhost:9001   user lakehouse, password MINIO_ROOT_PASSWORD in .env
  Trino        http://localhost:8085   any user name, no password
  Alert mail   http://localhost:8025   everything Grafana sends arrives here, nothing leaves the laptop
  Prometheus   http://localhost:9090

'@
    $sql = @'
SELECT p.label AS what, s.label AS step, count(*) AS tables, max(finished_at)::timestamp(0) AS last_update_utc,
       CASE WHEN bool_or(status = 'failed') THEN 'failed' WHEN bool_and(status = 'skipped') THEN 'nothing new' ELSE 'done' END AS result
FROM (SELECT DISTINCT ON (pipeline, layer, table_name) * FROM ops.job_run
      WHERE finished_at IS NOT NULL AND layer <> 'dag' ORDER BY pipeline, layer, table_name, finished_at DESC) latest
JOIN ops.label p ON p.kind = 'pipeline' AND p.name = pipeline
JOIN ops.label s ON s.kind = 'step' AND s.name = layer
GROUP BY p.sort_order, 1, s.sort_order, 2 ORDER BY p.sort_order, s.sort_order
'@
    docker compose exec -T platform-db psql -U platform_admin -d ops -c $sql
}

function Read-PlatformDb([string]$Database, [string]$Sql) {
    $ErrorActionPreference = 'Continue'  # no answer is an answer too
    (docker compose exec -T platform-db psql -U platform_admin -d $Database -tAc $Sql 2>$null | Out-String).Trim()
}

function Start-Dag([string]$Dag) {
    if (-not $Dag) { throw 'Name a DAG, for example: .\run.cmd run dag_hr_history' }
    if ((Read-PlatformDb airflow "SELECT is_paused FROM dag WHERE dag_id = '$Dag'") -eq 't') {
        throw "$Dag is switched off in Airflow, so it would wait forever. Switch it on: docker compose exec airflow-scheduler airflow dags unpause $Dag"
    }
    $run = "manual__$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmss'))"
    Invoke-Airflow dags trigger $Dag --run-id $run | Out-Null
    Write-Host "Started $Dag ($run)"
    $sql = @"
SELECT r.state || '|' || count(*) FILTER (WHERE t.state IN ('success', 'skipped')) || ' of ' || count(*) || ' steps done'
       || coalesce(', now: ' || string_agg(t.task_id, ', ') FILTER (WHERE t.state = 'running'), '')
FROM dag_run r JOIN task_instance t USING (dag_id, run_id) WHERE r.dag_id = '$Dag' AND r.run_id = '$run' GROUP BY r.state
"@
    $shown = ''
    $silent = 0
    # Four hours: the longest DAG may take three, and it may have to wait for another one first.
    for ($try = 0; $try -lt 4 * 60 * 12; $try++) {
        Start-Sleep -Seconds 5
        $state, $progress = (Read-PlatformDb airflow $sql) -split '\|', 2
        if ($state) { $silent = 0 } else { $silent++ }
        if ($silent -ge 24) { throw "There is no answer about $Dag for 2 minutes. What is running? .\run.cmd status" }
        if ($state -eq 'queued') { $progress = 'waiting for its turn' }
        if ($progress -and $progress -ne $shown) {
            Write-Host "$(Get-Date -Format HH:mm:ss)  $progress"
            $shown = $progress
        }
        if ($state -notin '', 'queued', 'running') { break }
    }
    if ($state -in 'queued', 'running') { throw "$Dag is still '$state' after 4 hours. Does the scheduler run? .\run.cmd status" }
    if ($state -ne 'success') { throw "$Dag finished as '$state'. See http://localhost:8080/dags/$Dag" }
    Write-Host "$Dag finished: success" -ForegroundColor Green
}

switch ($Command) {
    'up' { Start-Platform }
    'down' {
        Assert-NoJobs -StopThem:$Force
        Invoke-Native docker compose down
    }
    'status' { Show-Status }
    'data' { Invoke-Tools tools.data_generator }
    'load-history' {
        if (Read-PlatformDb ops "SELECT value FROM ops.platform_state WHERE name = 'history_loaded'") {
            throw 'The first load is finished, and it works only once: from now on the regular updates add what is new. ' +
                'Update now: .\run.cmd run dag_hr_history. Start again from nothing, which deletes all data: .\run.cmd reset, then up, then load-history'
        }
        if (-not (Test-Path data/excel/hr_app.xlsx)) { Invoke-Tools tools.data_generator }
        Invoke-Tools src.sources.hr.load_history prepare
        Start-Dag dag_load_history
    }
    'run' { Start-Dag $Rest[0] }
    'test' {
        $env:CODE_VERSION = Get-CodeVersion  # it builds images too, and they should be the same as those of `up`
        & "$PSScriptRoot\scripts\test.ps1" @Rest
    }
    'activity' { Invoke-Tools tools.activity @Rest }
    'drill' { & "$PSScriptRoot\scripts\drill.ps1" @Rest }
    'resync' { Invoke-Resync }
    'backup' {
        Assert-Docker
        Assert-NoJobs -StopThem:$Force
        $running = Get-Running
        if (@($running) -notcontains 'platform-db' -or @($running) -notcontains 'source-db') {
            throw 'The databases are off, so they cannot be copied. Start the platform first: .\run.cmd up'
        }
        $writers = @('capture', 'airflow-scheduler' | Where-Object { $_ -in $running })
        try {
            if ($writers) { Invoke-Native docker compose stop @writers }
            Assert-NoJobs -StopThem:$Force  # one may have started just before
            & "$PSScriptRoot\scripts\backup.ps1" save
        }
        finally { if ($writers) { Invoke-Native docker compose start @writers } }
    }
    'restore' {
        Assert-Docker
        Assert-NoJobs -StopThem:$Force
        if (-not (Test-Path .env)) {
            throw 'First put the .env that belongs to this backup into this folder. With another PII_HASH_KEY every personal number would get another code.'
        }
        # It always asks. -Force is about the job above, and whoever stops a job hasn't said yes to replacing all data.
        & "$PSScriptRoot\scripts\backup.ps1" restore $Rest[0]
        Start-Platform
        # A backup can't contain the place where capture was in the change log. So it needs a new full copy.
        if (Read-PlatformDb ops "SELECT value FROM ops.platform_state WHERE name = 'source_loaded'") { Invoke-Resync }
    }
    'sql' { docker compose exec trino trino --catalog lakehouse }
    'logs' { docker compose logs -f --tail 100 $Rest[0] }
    'save-images' { & "$PSScriptRoot\scripts\save-images.ps1" }
    'reset' {
        # Like restore: -Force stops a job, and is no yes to deleting everything.
        Assert-NoJobs -StopThem:$Force
        $answer = Read-Host 'This deletes every table, file, run log and dashboard state of this project. Type DELETE to continue'
        if ($answer -cne 'DELETE') { Write-Host "Nothing was deleted: the answer was '$answer', not DELETE."; return }
        Assert-NoJobs -StopThem:$Force  # one may have started just before
        Invoke-Native docker compose --profile jobs down --volumes --remove-orphans
        Write-Host 'All project data deleted. Run .\run.cmd up to start clean.'
    }
    default { Get-Help $PSCommandPath -Detailed }
}
