<#
Stop the local web app and worker. Data is always kept. Safe to run repeatedly and after an
interrupted start (stale PID files are detected and never used to stop an unrelated process).

    powershell -ExecutionPolicy Bypass -File scripts\local-down.ps1                # stop app + worker
    powershell -ExecutionPolicy Bypass -File scripts\local-down.ps1 -StopDatabase  # also stop the PostgreSQL container

-StopDatabase runs "docker compose stop postgres" (the container stops; the named volume and every
row in it are kept). This script never runs "docker compose down -v" and never removes a volume.
#>
param([switch]$StopDatabase)
. (Join-Path $PSScriptRoot 'local-common.ps1')
Stop-LocalStack
if ($StopDatabase) {
    Push-Location $script:Root
    try { docker compose stop postgres | Out-Null } finally { Pop-Location }
    Write-Host 'PostgreSQL container stopped (volume and data kept).'
}
Write-Host 'Local stack stopped.'
