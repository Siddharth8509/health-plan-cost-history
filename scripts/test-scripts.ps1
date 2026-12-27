<#
.SYNOPSIS
  Tests run.ps1 itself under the PowerShell that people use:  .\run.cmd test scripts

  It works on a copy in a temporary folder, with a pretended "docker". Nothing real is started, changed or read.
#>
$ErrorActionPreference = 'Stop'
$here = Split-Path $PSScriptRoot
$sandbox = Join-Path ([IO.Path]::GetTempPath()) "lakehouse-$([guid]::NewGuid().ToString('N'))"
$failed = 0

function Test-That([string]$What, [scriptblock]$Check) {
    Get-ChildItem $sandbox -Force -Filter .env | Remove-Item
    # Only the last value counts: what a script prints on its way is no answer.
    try { $good = $true -eq (& $Check | Select-Object -Last 1) } catch { $good = $false; $What += "  ($($_.Exception.Message))" }
    if ($good) { Write-Host "  ok      $What" } else { Write-Host "  FAILED  $What" -ForegroundColor Red; $script:failed++ }
}

function Get-Complaint([scriptblock]$Action) { try { & $Action 6>$null | Out-Null; '' } catch { $_.Exception.Message } }

# Takes the place of docker.exe, also in the scripts called from here (so everything is global). $answers says what comes back: part of a command = text, or an exit code.
function Use-Docker([hashtable]$Answers) {
    $global:answers = $Answers
    $global:calls = @()
    $global:projects = @()
    function script:docker {
        $line = "$args"
        $global:calls += $line
        $global:LASTEXITCODE = 0
        # Which platform a call would reach
        $global:projects += if ($line -match '--project-name (\S+)') { $Matches[1] } elseif ($env:COMPOSE_PROJECT_NAME) { $env:COMPOSE_PROJECT_NAME } else { 'the real one' }
        if ($args[0] -eq 'save') { Set-Content $args[3] 'an image' }
        if ($line -match '^compose cp \w+-db:\S+ (.+)$') { Set-Content $Matches[1] 'a dump' }
        if ($line -match ' -v (.+):/backup .* -cf /backup/files.tar') { Set-Content "$($Matches[1])/files.tar" 'the files' }
        foreach ($part in $global:answers.Keys) {
            if ($line -notlike "*$part*") { continue }
            $answer = $global:answers[$part]
            if ($answer -is [int]) { $global:LASTEXITCODE = $answer } else { $answer }
            return
        }
    }
}

# Should the pretended docker ever be missed, then the real one reaches nothing: nobody listens at this address.
$dockerHost = $env:DOCKER_HOST
$env:DOCKER_HOST = 'tcp://127.0.0.1:1'
New-Item -ItemType Directory $sandbox | Out-Null
try {
    Copy-Item "$here\run.ps1", "$here\run.cmd", "$here\.env.example" $sandbox
    foreach ($script in Get-ChildItem $here, $PSScriptRoot -Filter *.ps1) {
        Test-That "$($script.Name) can be read by PowerShell $($PSVersionTable.PSVersion.Major)" {
            $problems = $null
            [void][Management.Automation.Language.Parser]::ParseFile($script.FullName, [ref]$null, [ref]$problems)
            $problems.Count -eq 0
        }
    }
    # A copy with another name, and with ports that nobody uses: the real platform may be running on this computer
    (Get-Content "$here\docker-compose.yml") -replace '^name: .*', 'name: only-a-test' -replace '127\.0\.0\.1:\d+:', '127.0.0.1:1:' |
        Set-Content "$sandbox\docker-compose.yml"
    . "$sandbox\run.ps1" help | Out-Null
    function Start-Sleep { }  # the tests don't wait

    Test-That 'the real Docker cannot be reached from these tests' {
        $ErrorActionPreference = 'Continue'
        docker.exe version --format '{{.Server.Version}}' 2>$null | Out-Null
        $LASTEXITCODE -ne 0
    }
    if ($failed) { throw 'Stopped here: the tests below delete and restore, and that may never reach the real platform.' }
    Test-That 'Docker is off: one clear sentence' { (Get-Complaint { Assert-Docker }) -like 'Docker Desktop is not running*' }

    Use-Docker @{ 'volume ls' = '' }
    Test-That 'first start: every password in .env is filled in' {
        Initialize-Env 6>$null
        $lines = Get-Content "$sandbox\.env"
        $lines.Count -eq (Get-Content "$sandbox\.env.example").Count -and -not ($lines -match '^[A-Z_]+=$')
    }
    Test-That 'a second start keeps the passwords' {
        Set-Content "$sandbox\.env" 'KEPT=yes'
        Initialize-Env
        (Get-Content "$sandbox\.env") -eq 'KEPT=yes'
    }
    Use-Docker @{ 'volume ls' = 'another_platform-db', 'benefits-lakehouse-test_platform-db' }
    Test-That 'data of other projects does not matter' { (Get-Complaint { Initialize-Env }) -eq '' }
    Use-Docker @{ 'volume ls' = 'benefits-lakehouse_minio', 'benefits-lakehouse_platform-db' }
    Test-That 'no .env, but old data: stops, and makes no new passwords' {
        (Get-Complaint { Initialize-Env }) -like '*earlier start*' -and -not (Test-Path "$sandbox\.env")
    }

    Use-Docker @{ 'info' = "$([long](8GB))" }
    Test-That 'too little memory for Docker: a warning' { "$(Assert-Docker 3>&1)" -like '*memory*' }
    Use-Docker @{ 'info' = "$([long](15.3 * 1GB))" }
    Test-That 'enough memory: no warning' { "$(Assert-Docker 3>&1)" -eq '' }

    Use-Docker @{ 'is_paused' = 't' }
    Test-That 'a DAG that is switched off is not started' { (Get-Complaint { Start-Dag dag_hr_history }) -like '*switched off*' }
    Use-Docker @{ 'is_paused' = 'f'; 'dag_run' = 'success|4 of 4 steps done' }
    Test-That 'a DAG that ends well' { (Get-Complaint { Start-Dag dag_hr_history }) -eq '' }
    Use-Docker @{ 'is_paused' = 'f'; 'dag_run' = 'failed|2 of 4 steps done' }
    Test-That 'a DAG that fails' { (Get-Complaint { Start-Dag dag_hr_history }) -like "*finished as 'failed'*" }
    Use-Docker @{ 'is_paused' = 'f'; 'dag_run' = '' }
    Test-That 'no answer from the database: gives up, not endless' { (Get-Complaint { Start-Dag dag_hr_history }) -like '*no answer*' }
    Use-Docker @{ 'is_paused' = 'f'; 'dag_run' = 'queued|0 of 4 steps done' }
    Test-That 'a DAG that never starts: gives up, not endless' { (Get-Complaint { Start-Dag dag_hr_history }) -like "*still 'queued'*" }

    # The first start, on a computer that has nothing but Docker
    $own = 'benefits-lakehouse/spark:local', 'benefits-lakehouse/dbt:local'
    $new = @{ 'info' = "$([long](15.3 * 1GB))"; 'config --images' = $own + 'trinodb/trino:484' + $own[0]; 'image inspect' = 1 }
    $built = $new.Clone(); $built['image inspect'] = '2026-12-24T10:00:00.123456789Z', '2026-12-26T18:30:00.123456789Z'
    function Invoke-Up { "$(& "$sandbox\run.ps1" up 3>&1 6>&1 | ForEach-Object { "$_" })" }
    New-Item -ItemType Directory "$sandbox\.git" | Out-Null
    $path = $env:PATH
    $env:PATH = "$env:SystemRoot\System32"
    Use-Docker $built
    Test-That 'up: without git it starts as well, and nobody knows which code it is' {
        (Get-Complaint { Invoke-Up }) -eq '' -and [bool]($calls -match ' up -d') -and $env:CODE_VERSION -eq 'unknown'
    }
    $env:PATH = $path
    foreach ($changes in '', ' M src/utils/spark.py') {
        function script:git {
            $global:calls += "git $args"
            if ($args[0] -eq 'log') { 'abc1234' } elseif ($args[0] -eq 'status') { $changes }
        }
        Use-Docker $built
        $wanted = if ($changes) { 'abc1234+changes' } else { 'abc1234' }
        Test-That "up: tells the images which code they have: $wanted" {
            Invoke-Up | Out-Null
            $env:CODE_VERSION -eq $wanted -and [bool]($calls -like 'git config core.hooksPath*') -and -not ($calls -match '^git (log|status).*(docs|tests)')
        }
    }
    Remove-Item function:git; Remove-Item "$sandbox\.git"
    Test-That 'up: says nothing about a long wait when the images are there' {
        $said = Invoke-Up
        [bool]($calls -match ' up -d') -and $said -notlike '*half an hour*'
    }
    Use-Docker $built
    Test-That 'up: the database first, then its new tables and columns, and only then the programs that write to them' {
        Invoke-Up | Out-Null
        $order = $calls -match ' up | exec ' -replace '^compose '  # what comes after these three only shows the status
        ($order -like 'up *').Count -eq 2 -and $order[0] -eq 'up -d --wait platform-db' -and $order[1] -like 'exec -T platform-db *update.sh' -and
            $order[2] -eq 'up -d --wait --remove-orphans'
    }
    Use-Docker ($built + @{ 'update.sh' = 3 })
    Test-That 'up: the new tables and columns fail, so nothing else starts and it says why' {
        (Get-Complaint { Invoke-Up }) -like '*run log*' -and [bool]($calls -like '*update.sh') -and -not ($calls -like '*--remove-orphans')
    }
    Use-Docker ($built + @{ '--wait platform-db' = 1 })
    Test-That 'up: the database does not start, so nothing else does' {
        (Get-Complaint { Invoke-Up }) -like '*run.cmd logs*' -and -not ($calls -match 'update.sh|--remove-orphans')
    }
    Use-Docker $new
    Test-That 'up: says before the first build what happens and how long that can take' { (Invoke-Up) -like '*GB*half an hour*' }
    $offline = $built.Clone(); $offline[' build '] = 17
    Use-Docker $offline
    Test-That 'up: no internet, but there are images, so it starts with those and says how old they are' {
        $said = Invoke-Up
        $said -match '2026-12-2[67] \d\d:\d\d' -and $said -like '*not in them*' -and [bool]($calls -match ' up -d')
    }
    $offline['image inspect'] = '2026-12-26T18:30:00.123456789Z'
    Use-Docker $offline
    Test-That 'up: no internet and one image is missing, so it stops and says what it needs' {
        (Get-Complaint { Invoke-Up }) -like '*internet*' -and -not ($calls -match ' up -d')
    }
    $other = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0); $other.Start()
    $taken = $other.LocalEndpoint.Port
    $plain = Get-Content "$sandbox\docker-compose.yml" -Raw
    Set-Content "$sandbox\docker-compose.yml" $plain.Replace('127.0.0.1:1:3000', "127.0.0.1:${taken}:3000")
    Use-Docker $built
    Test-That 'up: another program has a port, so it says which one and whose it is, before it builds anything' {
        $complaint = Get-Complaint { Invoke-Up }
        $complaint -like "*$taken (grafana)*docker-compose.yml*" -and -not ($calls -match ' build | up -d')
    }
    Use-Docker ($built + @{ 'ps --services' = 'grafana' })
    Test-That 'up: our own Grafana has that port, and that is fine' { (Get-Complaint { Invoke-Up }) -eq '' }
    $other.Stop()
    Set-Content "$sandbox\docker-compose.yml" $plain

    # Jobs run next to the platform, so Docker Compose neither sees nor stops them
    foreach ($command in 'up', 'down') {
        Use-Docker @{ 'ps --filter label=benefits-lakehouse.job' = '1a2b3c4d5e6f silver_hr_scd2, Up 2 minutes'; 'info' = "$([long](15.3 * 1GB))" }
        Test-That "${command}: a job is running, so it says which one and changes nothing" {
            (Get-Complaint { & "$sandbox\run.ps1" $command }) -like '*silver_hr_scd2, Up 2 minutes*' -and -not ($calls -match ' (up|down|build|stop) ')
        }
        Test-That "$command -Force: stops that job first" {
            $global:calls = @()
            Get-Complaint { & "$sandbox\run.ps1" $command -Force } | Out-Null
            $order = $calls -match '^stop 1a2b3c4d5e6f$|^compose (up|down)'
            $order.Count -ge 2 -and $order[0] -like 'stop *'
        }
    }
    Use-Docker @{ 'info' = "$([long](15.3 * 1GB))" }
    Test-That 'down: nothing is running' { (Get-Complaint { & "$sandbox\run.ps1" down }) -eq '' -and $calls -like 'compose down*' }

    Use-Docker @{}
    Test-That 'activity: passes on everything, such as --seed' {
        & "$sandbox\run.ps1" activity 300 --seed 7
        & "$sandbox\run.ps1" activity
        $calls[0] -like '* tools.activity 300 --seed 7' -and $calls[1] -like '* tools.activity'
    }
    Use-Docker @{ 'history_loaded' = '2026-12-26T18:17:36' }
    Test-That 'load-history a second time: says why not, before anything starts' {
        (Get-Complaint { & "$sandbox\run.ps1" load-history }) -like '*reset*' -and -not ($calls -match 'prepare|trigger')
    }
    Use-Docker @{ 'history_loaded' = ''; 'is_paused' = 'f'; 'dag_run' = 'success|9 of 9 steps done' }
    Test-That 'load-history the first time' {
        (Get-Complaint { & "$sandbox\run.ps1" load-history }) -eq '' -and ($calls -match 'prepare').Count -eq 1
    }

    function Reset-Data([string]$Answer, [switch]$Force) {
        $global:typed = $Answer
        function global:Read-Host { $global:asked++; $global:typed }
        $global:asked = 0
        $global:calls = @()
        try { Get-Complaint { & "$sandbox\run.ps1" reset -Force:$Force } } finally { Remove-Item function:global:Read-Host }
    }
    Use-Docker @{}
    foreach ($force in $false, $true) {
        Test-That "reset, with -Force: ${force}: asks first, and any other answer deletes nothing" {
            (Reset-Data 'delete' -Force:$force) -eq '' -and $asked -eq 1 -and -not ($calls -match ' down ')
        }
        Test-That "reset, with -Force: ${force}: deletes after DELETE" {
            (Reset-Data 'DELETE' -Force:$force) -eq '' -and $asked -eq 1 -and ($calls -like 'compose * down --volumes*').Count -eq 1
        }
    }
    Use-Docker @{ 'ps --filter label=benefits-lakehouse.job' = '1a2b3c4d5e6f silver_hr_scd2, Up 2 minutes' }
    Test-That 'reset: a job is running, so it says which one, asks nothing and deletes nothing' {
        (Reset-Data 'DELETE') -like '*silver_hr_scd2, Up 2 minutes*' -and $asked -eq 0 -and -not ($calls -match '^stop | down ')
    }
    Test-That 'reset -Force: stops that job, and still asks' {
        (Reset-Data 'no' -Force) -eq '' -and $asked -eq 1 -and $calls -contains 'stop 1a2b3c4d5e6f' -and -not ($calls -match ' down ')
    }
    # Through run.cmd, as somebody would type it. Never DELETE here: that the answer arrives unchanged is enough.
    Test-That 'reset: the answer can be piped in' { "$('some answer' | & "$sandbox\run.cmd" reset)" -like "*Nothing was deleted*'some answer'*" }

    New-Item -ItemType Directory "$sandbox\scripts" | Out-Null
    Copy-Item "$here\docker" $sandbox -Recurse
    Copy-Item "$PSScriptRoot\*.ps1" "$sandbox\scripts"
    $sources = 'tools\data_generator\rules.py', 'config\test.yaml', 'src\sources\hr\tables.py', 'src\sources\plan_feed\schema.py'
    $generator = $sources + 'tools\data_generator\__pycache__\rules.pyc'
    $workbooks = 'data\test\excel\hr_app.xlsx', 'data\test\excel\plan_feed.xlsx'
    foreach ($file in $generator + $workbooks) { New-Item -ItemType File -Force "$sandbox\$file" | Out-Null }
    function Set-Age([string]$File, [int]$Days) { (Get-Item "$sandbox\$File").LastWriteTime = (Get-Date).AddDays(-$Days) }
    function Test-MakesData { & "$sandbox\scripts\integration.ps1" 6>$null; [bool]($calls -like '*tools.data_generator*') }
    foreach ($file in $generator) { Set-Age $file 3 }
    foreach ($file in $workbooks) { Set-Age $file 2 }
    Use-Docker @{ 'image inspect' = 1 }
    Test-That 'save-images: everything we download, also what the Dockerfiles start from, and nothing we build' {
        & "$sandbox\scripts\save-images.ps1" 6>$null
        $script:saved = $calls -like 'save *' -replace '^save (\S+) .*', '$1'
        $wanted = 'trinodb/trino:', 'apache/spark:', 'apache/airflow:', 'grafana/grafana:', 'ghcr.io/astral-sh/uv:', 'postgres:16.'
        -not ($wanted | Where-Object { $name = $_; -not ($saved -like "$name*") }) -and -not ($saved -like 'benefits-lakehouse*') -and
            ($calls -like 'pull *').Count -eq $saved.Count
    }
    Test-That 'save-images: an image that is pinned by digest keeps its name, or nobody finds the copy' {
        $saved -like 'python:3.*' -and -not ($saved -like '*@*') -and ($calls -match '^tag python:\S+@sha256:\w+ python:[^@]+$').Count -eq 1
    }
    Use-Docker @{ ' build ' = 17 }
    Test-That 'integration: an image that cannot be built ends the test, before anything starts' {
        & "$sandbox\scripts\integration.ps1" 6>$null
        $LASTEXITCODE -eq 1 -and -not ($calls -like '* up *')
    }
    Use-Docker @{ ' run ' = 3 }
    Test-That 'integration: builds its own database first, and passes on what the tests said' {
        & "$sandbox\scripts\integration.ps1" 6>$null
        $code = $LASTEXITCODE
        $code -eq 3 -and ($calls -like '*lakehouse-test* build *source-db*').Count -eq 1 -and $calls[-1] -like '*lakehouse-test* down --volumes*'
    }
    Use-Docker @{}
    Test-That 'integration: keeps test data that is newer than its generator' { -not (Test-MakesData) }
    Set-Age 'tools\data_generator\__pycache__\rules.pyc' 1
    Test-That 'integration: a file that Python left behind is no change' { -not (Test-MakesData) }
    foreach ($file in $sources) {
        Set-Age $file 1
        Use-Docker @{}
        Test-That "integration: makes the test data again after a change in $file" { Test-MakesData }
        Set-Age $file 3
    }

    $services = 'source-db', 'platform-db', 'minio', 'capture', 'airflow-scheduler', 'grafana'
    $memory = "$([long](15.3 * 1GB))"
    function Get-Backups { @(Get-ChildItem "$sandbox\backups" -ErrorAction SilentlyContinue) }
    Use-Docker @{ 'ps --services' = $services; 'info' = $memory; 'hmac' = 'aaaabbbbcccc' }
    Test-That 'backup: first stops what writes, then the databases, then the files, then starts it again' {
        & "$sandbox\run.ps1" backup 6>$null
        $steps = $calls -match ' stop | pg_dump .*-f | -cf | start ' -replace '.* (stop|pg_dump|-cf|start) .*', '$1'
        "$steps" -eq 'stop pg_dump pg_dump pg_dump pg_dump -cf start' -and $calls -contains 'compose stop capture airflow-scheduler' -and
            $calls -contains 'compose start capture airflow-scheduler'
    }
    $backup = Join-Path "$sandbox\backups" "$(Get-Backups | Select-Object -First 1)"
    Test-That 'backup: one folder with everything in it, which says that .env is not' {
        $files = (Get-ChildItem $backup).Name | Sort-Object
        (Get-Backups).Count -eq 1 -and "$files" -eq 'about.txt airflow.dump files.tar hr_app.dump iceberg_catalog.dump ops.dump' -and
            (Get-Content "$backup\about.txt" -Raw) -match '(?s)\.env.*PII_HASH_KEY.*aaaabbbbcccc'
    }
    foreach ($problem in ' -cf ', 'iceberg_catalog', 'pg_restore') {
        Use-Docker @{ 'ps --services' = $services; 'info' = $memory; 'hmac' = 'aaaabbbbcccc'; $problem = 1 }
        Test-That "backup: '$($problem.Trim())' fails, so it leaves no half copy, and starts capture and the scheduler again" {
            (Get-Complaint { & "$sandbox\run.ps1" backup }) -like '*failed*' -and (Get-Backups).Count -eq 1 -and $calls[-1] -like 'compose start *'
        }
    }
    Use-Docker @{ 'ps --services' = 'source-db', 'platform-db', 'minio'; 'info' = $memory; 'hmac' = 'aaaabbbbcccc' }
    Test-That 'backup: does not start what was not running' {
        Microsoft.PowerShell.Utility\Start-Sleep 1  # the name of a backup is its time
        & "$sandbox\run.ps1" backup 6>$null
        -not ($calls -match ' (stop|start) ') -and (Get-Backups).Count -eq 2
    }
    Use-Docker @{ 'ps --services' = 'grafana'; 'info' = $memory }
    Test-That 'backup: the platform is off, so it says what to do' { (Get-Complaint { & "$sandbox\run.ps1" backup }) -like '*run.cmd up*' }
    Use-Docker @{ 'ps --filter label=benefits-lakehouse.job' = '1a2b3c4d5e6f silver_hr_scd2, Up 2 minutes'; 'info' = $memory }
    Test-That 'backup and restore: not while a job is running' {
        (Get-Complaint { & "$sandbox\run.ps1" backup }) -like '*silver_hr_scd2*' -and
            (Get-Complaint { & "$sandbox\run.ps1" restore $backup }) -like '*silver_hr_scd2*' -and -not ($calls -match ' (stop|build|exec) ')
    }

    function Test-Untouched { -not ($calls -match ' stop| up | build |--clean|rm -rf|resync') }
    function Restore-Backup([string]$Folder, [string]$Answer, [switch]$Force) {
        $global:typed = $Answer
        function global:Read-Host { $global:asked++; $global:typed }
        $global:asked = 0
        $global:calls = @()
        Set-Content "$sandbox\.env" 'KEPT=yes'
        try { Get-Complaint { & "$sandbox\run.ps1" restore $Folder -Force:$Force } } finally { Remove-Item function:global:Read-Host }
    }
    $good = @{ 'info' = $memory; 'hmac' = 'aaaabbbbcccc'; 'source_loaded' = '2026-12-26T18:17:36'; 'is_paused' = 'f'; 'dag_run' = 'success|4 of 4 steps done' }
    Use-Docker $good
    Test-That 'restore: without a folder, or with a wrong one, it says which ones there are' {
        $name = Split-Path $backup -Leaf
        (Restore-Backup '' 'RESTORE') -like "*$name*" -and (Restore-Backup 'backups\last_week' 'RESTORE') -like "*$name*" -and (Test-Untouched)
    }
    Test-That 'restore: asks first, and any other answer changes nothing' {
        (Restore-Backup $backup 'yes') -like '*Nothing was changed*' -and $asked -eq 1 -and (Test-Untouched)
    }
    Test-That 'restore: without .env it stops, because new passwords and another key would be of no use' {
        $complaint = Get-Complaint { & "$sandbox\run.ps1" restore $backup -Force }
        $complaint -like '*.env*' -and (Test-Untouched) -and -not (Test-Path "$sandbox\.env")
    }
    Use-Docker ($good + @{ 'pg_restore -f /dev/null' = 1 })
    Test-That 'restore: a copy that cannot be read changes nothing' { (Restore-Backup $backup 'RESTORE') -like '*failed*' -and (Test-Untouched) }
    $other = $good.Clone(); $other['hmac'] = 'ddddeeeeffff'
    Use-Docker $other
    Test-That 'restore: another PII_HASH_KEY changes nothing' { (Restore-Backup $backup 'RESTORE') -like '*PII_HASH_KEY*' -and (Test-Untouched) }
    Use-Docker $good
    Test-That 'restore: by its name alone, then everything in order, and a new full copy of the HR database at the end' {
        $complaint = Restore-Backup (Split-Path $backup -Leaf) 'RESTORE'
        $order = 'compose stop$', ' up -d --wait source-db platform-db$', 'pg_drop_replication_slot', '--clean .*', 'rm -rf landing lakehouse',
            ' up -d --wait platform-db$', 'update.sh$', ' up -d --wait --remove-orphans$', 'compose stop capture$', 'capture.resync$', 'compose start capture$', 'dags trigger dag_hr_history'
        $at = $order | ForEach-Object { $pattern = $_; [Array]::FindIndex([string[]]$calls, [Predicate[string]] { param($c) $c -match $pattern }) }
        $complaint -eq '' -and $asked -eq 1 -and -not ($at -eq -1) -and "$at" -eq "$($at | Sort-Object)" -and ($calls -match ' --clean ').Count -eq 4
    }
    Use-Docker ($good + @{ 'ps --filter label=benefits-lakehouse.job' = '1a2b3c4d5e6f silver_hr_scd2, Up 2 minutes' })
    Test-That 'restore -Force: stops the job, and still asks' {
        (Restore-Backup $backup 'no' -Force) -like '*Nothing was changed*' -and $asked -eq 1 -and $calls -contains 'stop 1a2b3c4d5e6f' -and (Test-Untouched) -and
            (Restore-Backup $backup 'RESTORE' -Force) -eq '' -and $asked -eq 1 -and [bool]($calls -match ' --clean ')
    }
    $empty = $good.Clone(); $empty['source_loaded'] = ''
    Use-Docker $empty
    Test-That 'restore: a platform from before the first load needs no full copy' {
        (Restore-Backup $backup 'RESTORE') -eq '' -and $calls -match ' --clean ' -and -not ($calls -match 'resync|trigger')
    }
    Remove-Item "$backup\files.tar"
    Test-That 'restore: a folder in which something is missing changes nothing' {
        (Restore-Backup $backup 'RESTORE') -like '*files.tar*' -and (Test-Untouched)
    }

    Microsoft.PowerShell.Utility\Start-Sleep 1
    foreach ($problem in 'nothing', ' build ', 'restore_check go_on', ' pg_dump ') {
        Use-Docker @{ 'hmac' = 'aaaabbbbcccc'; 'restore_check contents' = '= gold.employee [90]', '= ops.job_run [4]'; $problem = 1 }
        Test-That "test restore, where '$($problem.Trim())' fails: never reaches the real platform, and leaves nothing behind" {
            $there = (Get-Backups).Count
            $complaint = Get-Complaint { & "$sandbox\scripts\test-restore.ps1" }
            "$($projects | Sort-Object -Unique)" -eq 'benefits-lakehouse-test' -and ($complaint -eq '') -eq ($problem -eq 'nothing') -and
                (Get-Backups).Count -eq $there -and -not $env:COMPOSE_PROJECT_NAME -and $calls[-1] -like '* down --volumes *'
        }
    }

    Use-Docker @{ 'hmac' = 'aaaabbbbcccc'; 'restore_check contents' = 'a warning of Spark' }
    Test-That 'test restore: when nothing was found, nothing was proven' {
        (Get-Complaint { & "$sandbox\scripts\test-restore.ps1" }) -like '*nothing in it*' -and -not ($calls -match 'pg_dump')
    }

    # test.ps1 starts other programs, which don't see the function above. So here "docker" is a file. Every part waits until
    # the other three run as well: one after the other, that never happens. Integration may only start after unit.
    New-Item -ItemType Directory "$sandbox\bin" | Out-Null
    Set-Content "$sandbox\bin\docker.cmd" -Encoding ascii @'
@echo off
cd /d "%~dp0"
set part=
echo %* | findstr /c:" build --quiet " >nul && exit /b 0
for %%w in (%*) do (
    if "%%~w"=="scripts/check.sh" set part=unit
    if "%%~w"=="dag-tests" set part=dags
    if "%%~w"=="dbt-job" set part=dbt
    if "%%~w"=="tools.dashboards.live" set part=dashboards
    if "%%~w"=="integration-tests" set part=integration
)
if "%part%"=="" exit /b 0
if "%part%"=="integration" if not exist unit.done exit /b 9
if not "%FAKE_FAILS%"=="nothing" echo output of %part%: 5 passed
if "%part%"=="integration" exit /b 0
echo x> %part%.started
for /l %%i in (1,1,15) do if not exist all.started (
    if exist unit.started if exist dags.started if exist dbt.started if exist dashboards.started echo x> all.started
    if not exist all.started ping -n 2 127.0.0.1 >nul
)
if not exist all.started exit /b 9
echo x> %part%.done
if "%part%"=="%FAKE_FAILS%" exit /b 3
'@
    function Invoke-Tests([string]$Fails, [string[]]$Parts) {
        Get-ChildItem "$sandbox\bin\*" -Include *.started, *.done | Remove-Item
        $path = $env:PATH; $env:PATH = "$sandbox\bin;$path"; $env:FAKE_FAILS = $Fails
        $global:complaint = ''
        $lines = [Collections.Generic.List[string]]::new()  # keeps what was said before it stopped
        try { & "$sandbox\scripts\test.ps1" @Parts 6>&1 | ForEach-Object { $lines.Add("$_") } }
        catch { $global:complaint = $_.Exception.Message } finally { $env:PATH = $path }
        $lines -join "`n"
    }
    Remove-Item function:docker
    Test-That 'test: parts that do not depend on each other run at the same time, one line for each' {
        $script:said = Invoke-Tests '' unit, dags, dbt, dashboards, integration
        $complaint -eq '' -and ([regex]::Matches($said, '(?m)^PASS  .* 5 passed')).Count -eq 5 -and $said -notlike '*output of*'
    }
    Test-That 'test: the log of the integration tests stays, also after a success, and it says where' {
        $said -like '*data\test\integration.log*' -and (Get-Content "$sandbox\data\test\integration.log" -Raw) -like '*output of integration*'
    }
    Test-That 'test: unit, DAG and integration tests that say nothing are no success' {
        $said = Invoke-Tests nothing unit, dags, dbt, dashboards, integration
        $bad = [regex]::Matches($said, '(?m)^FAIL  (\w+)') | ForEach-Object { $_.Groups[1].Value } | Sort-Object
        "$bad" -eq 'dags integration unit' -and ([regex]::Matches($said, '(?m)^PASS  ')).Count -eq 2
    }
    Test-That 'test: a part that fails says so, shows what it printed, and does not stop the others' {
        $said = Invoke-Tests dbt unit, dags, dbt, dashboards
        $complaint -like '*dbt*' -and ([regex]::Matches($said, '(?m)^PASS  ')).Count -eq 3 -and $said -match '(?m)^FAIL  dbt' -and
            $said -like '*output of dbt*' -and $said -notlike '*output of unit*'
    }

    Remove-Item "$sandbox\data\test\excel\plan_feed.xlsx"
    Use-Docker @{}
    Test-That 'integration: makes the test data again when one of the two workbooks is missing' { Test-MakesData }
}
finally {
    $env:DOCKER_HOST = $dockerHost
    Set-Location $here
    Remove-Item $sandbox -Recurse -Force -Confirm:$false
}
if ($failed) { Write-Host "$failed failed" -ForegroundColor Red; exit 1 }
Write-Host 'All good.'
exit 0
