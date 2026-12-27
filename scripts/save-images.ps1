<#
.SYNOPSIS
  Keeps local copies of every image this project downloads, in the folder images\ (about 5 GB).

  A pinned version is worth nothing when the image itself disappears from Docker Hub, which has happened to one of these already.
  What we build ourselves isn't saved: the Dockerfiles make it again from these.
  To put them back:  Get-ChildItem images\*.tar | ForEach-Object { docker load -i $_.FullName }
#>
Set-Location (Split-Path $PSScriptRoot)
$ErrorActionPreference = 'Continue'  # Docker writes normal messages to stderr; its exit code says whether it worked
New-Item -ItemType Directory -Force images | Out-Null
$files = @('docker-compose.yml') + (Get-ChildItem docker -Recurse -Filter Dockerfile).FullName
$images = Select-String -Path $files -Pattern '^\s*image:\s*(\S+)', '^FROM (\S+)', '--from=(\S+/\S+)' |
    ForEach-Object { $_.Matches[0].Groups[1].Value } |
    Where-Object { $_ -like '*:*' -and $_ -notlike 'benefits-lakehouse/*' } | Sort-Object -Unique
foreach ($image in $images) {
    $name = ($image -split '@')[0]
    $file = Join-Path images (($name -replace '[/:]', '_') + '.tar')
    if (Test-Path $file) { Write-Host "already saved  $name"; continue }
    # What a Dockerfile starts from is often only in the builder's cache, where it can't be saved from.
    docker image inspect --format ok $image 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { docker pull --quiet $image | Out-Null }
    # Saved by its digest, a copy has no name afterwards, and a Dockerfile wouldn't find it.
    if ($name -ne $image) { docker tag $image $name }
    docker save $name -o "$file.part"
    if ($LASTEXITCODE -ne 0) { throw "Could not save $name" }
    Move-Item "$file.part" $file
    Write-Host ('saved {0,5:N0} MB  {1}' -f ((Get-Item $file).Length / 1MB), $name)
}
