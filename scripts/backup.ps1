<#
.SYNOPSIS
  A copy of all data, and the way back.

    .\run.cmd backup            into a new folder under backups\
    .\run.cmd restore <name>    replaces everything the platform has now

  In a backup: the four databases (HR application, run log, list of tables, Airflow) and all files of the lakehouse.
  Not in it: see $about below. The most important one is .env.

  run.ps1 makes sure that nothing writes while this copies, and it starts the platform again after a restore.
#>
param(
    [Parameter(Mandatory, Position = 0)][ValidateSet('save', 'restore')][string]$Action,
    [Parameter(Position = 1)][string]$Name,
    [switch]$Force  # doesn't ask. Only for scripts/test-restore.ps1, on a platform that nobody uses
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)

# The list of tables is copied before the files it points to. The other way round, a file could be missing.
$databases = @(
    @{ Name = 'ops'; Service = 'platform-db'; Admin = 'platform_admin' }
    @{ Name = 'iceberg_catalog'; Service = 'platform-db'; Admin = 'platform_admin' }
    @{ Name = 'airflow'; Service = 'platform-db'; Admin = 'platform_admin' }
    @{ Name = 'hr_app'; Service = 'source-db'; Admin = 'hr_admin' }
)
$about = @'
A copy of all data of this project. To put it back:  .\run.cmd restore {0}

It has personal data in it that anybody can read, such as names, salaries and social security numbers. Keep it as safe
as the HR database itself, and on another disk than this one.

NOT in it:
- .env, with all passwords and PII_HASH_KEY. Keep a copy of that file somewhere else, apart from this folder. Without the
  same PII_HASH_KEY every personal number would get another code, so a restore with another one is refused.
- The program itself, which is in git, and the images: .\run.cmd save-images
- What starts empty again: the measurements in Prometheus, the log files of Airflow, the mailbox, and what somebody
  changed in Grafana by hand.

To recognise the key: {1}
'@

function Invoke-Docker {
    # Docker's normal messages go to stderr, and Windows PowerShell would take them for errors. Its exit code tells.
    $ErrorActionPreference = 'Continue'
    docker @args
    if ($LASTEXITCODE -ne 0) { $ErrorActionPreference = 'Stop'; throw "docker $args failed with exit code $LASTEXITCODE" }
}

function Get-KeyMark {
    # Twelve letters that only this PII_HASH_KEY gives. They don't tell what the key is.
    $code = "import hashlib, hmac, os; print(hmac.new(os.environ['PII_HASH_KEY'].encode(), b'backup', hashlib.sha256).hexdigest()[:12])"
    "$(Invoke-Docker compose --profile jobs run --rm --no-deps -T --entrypoint python tools-job -c $code)".Trim()
}

function Test-Copy([string]$Folder) {
    # Reads everything once, so that a file that is cut off or damaged is noticed now, and not when it is needed.
    $check = 'set -e; for f in /backup/*.dump; do pg_restore -f /dev/null $f; done; tar -tf /backup/files.tar > /dev/null'
    Invoke-Docker compose run --rm --no-deps -T -v "${Folder}:/backup:ro" --entrypoint bash platform-db -c $check
}

function Save-Everything {
    New-Item -ItemType Directory -Force backups | Out-Null
    $name = Get-Date -Format yyyy-MM-dd_HHmmss
    $folder = (New-Item -ItemType Directory "backups/$name.unfinished").FullName
    try {
        foreach ($db in $databases) {
            Write-Host "Copying the database $($db.Name) ..."
            Invoke-Docker compose exec -T $db.Service pg_dump -U $db.Admin -Fc -f /tmp/backup.dump $db.Name
            Invoke-Docker compose cp "$($db.Service):/tmp/backup.dump" "$folder/$($db.Name).dump"
            Invoke-Docker compose exec -T $db.Service rm /tmp/backup.dump
        }
        Write-Host 'Copying the files of the lakehouse ...'
        # As they are on the disk. A copy through the storage service would give them new dates and new checksums, and
        # then the pipelines would take every file for a new one.
        Invoke-Docker compose run --rm --no-deps -T --user 0:0 -v "${folder}:/backup" --entrypoint tar minio -C /bitnami/minio/data -cf /backup/files.tar landing lakehouse
        Write-Host 'Reading the copy once ...'
        Test-Copy $folder
        Set-Content "$folder/about.txt" ($about -f $name, (Get-KeyMark))
        Rename-Item $folder $name
    }
    catch { Remove-Item $folder -Recurse -Force -Confirm:$false; throw }
    $size = (Get-ChildItem "backups/$name" | Measure-Object Length -Sum).Sum / 1MB
    Write-Host ('Saved in backups\{0} ({1:N0} MB). Copy it to another disk.' -f $name, $size) -ForegroundColor Green
    Write-Host 'The file .env is NOT in it. Keep a copy of .env somewhere else: without its PII_HASH_KEY this backup is of no use.' -ForegroundColor Yellow
}

function Find-Backup {
    foreach ($path in "backups/$Name", $Name) {
        if ($Name -and (Test-Path $path -PathType Container)) { return (Resolve-Path $path).ProviderPath }
    }
    $there = (Get-ChildItem backups -Directory -ErrorAction SilentlyContinue | Where-Object Name -NotLike '*.unfinished').Name -join ', '
    throw "Say which backup: .\run.cmd restore <name>. There is: $(if ($there) { $there } else { 'none' })"
}

function Restore-Everything {
    $folder = Find-Backup
    $missing = @($databases | ForEach-Object { "$($_.Name).dump" }) + 'files.tar', 'about.txt' | Where-Object { -not (Test-Path "$folder/$_") }
    if ($missing) { throw "This backup is not complete, so nothing was changed. Missing: $($missing -join ', ')" }
    if ((Get-Content "$folder/about.txt" -Raw) -notlike "*To recognise the key: $(Get-KeyMark)*") {
        throw 'The PII_HASH_KEY in .env is not the one of this backup, so nothing was changed. Put the .env of that time back first.'
    }
    Write-Host 'Reading the copy once ...'
    Test-Copy $folder
    if (-not $Force) {
        $answer = Read-Host "This replaces everything the platform has now with $(Split-Path $folder -Leaf). Type RESTORE to continue"
        if ($answer -cne 'RESTORE') { throw 'Nothing was changed.' }
    }
    Invoke-Docker compose stop
    Invoke-Docker compose up -d --wait source-db platform-db
    # Postgres doesn't delete a database as long as somebody has a place in its change log.
    Invoke-Docker compose exec -T source-db psql -U hr_admin -d postgres -qtAc 'SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots'
    foreach ($db in $databases) {
        Write-Host "Putting back the database $($db.Name) ..."
        Invoke-Docker compose cp "$folder/$($db.Name).dump" "$($db.Service):/tmp/backup.dump"
        Invoke-Docker compose exec -T $db.Service pg_restore -U $db.Admin -d postgres --clean --if-exists --create --exit-on-error /tmp/backup.dump
        Invoke-Docker compose exec -T $db.Service rm /tmp/backup.dump
    }
    Write-Host 'Putting back the files of the lakehouse ...'
    $unpack = 'cd /bitnami/minio/data && rm -rf landing lakehouse && tar -xf /backup/files.tar'
    Invoke-Docker compose run --rm --no-deps -T --user 0:0 -v "${folder}:/backup:ro" --entrypoint bash minio -c $unpack
    Write-Host "Everything is as it was in $(Split-Path $folder -Leaf)." -ForegroundColor Green
}

if ($Action -eq 'save') { Save-Everything } else { Restore-Everything }
