<#
Explicit migration of the LOCAL development database, as the OWNER role. Never automatic.

    powershell -ExecutionPolicy Bypass -File scripts\local-migrate.ps1

When to run it: once on first setup, and after pulling commits that add files under
backend\migrations\versions (local-up.ps1 refuses to start and says so when the schema is behind).

1. Starts the PostgreSQL container if needed (existing volume, data kept).
2. Takes a pg_dump safety backup to .local-run\backups (git-ignored) and verifies it is a readable
   archive. The migration is aborted if the backup fails.
3. "alembic upgrade head" as the owner role (migrations never run as the runtime role). Already at
   head = no schema change.
4. Creates/updates the least-privilege runtime role "courier_app" and re-applies its grants.
Rows and volumes are never deleted. Stop the app first (local-down.ps1) when migrating.
#>
. (Join-Path $PSScriptRoot 'local-common.ps1')
Assert-Prerequisites
Import-LocalEnv
Import-RuntimeSecrets
if (Get-RunningProcess 'server') { throw 'The local app is running. Run scripts\local-down.ps1 before migrating.' }
Start-LocalDatabase

$dir = Join-Path $script:RunDir 'backups'
New-Item -ItemType Directory -Force $dir | Out-Null
$name = 'dev-{0}.dump' -f (Get-Date -Format 'yyyyMMdd-HHmmss')
$inContainer = "/tmp/$name"
Push-Location $script:Root
try {
    # No embedded double quotes: Windows PowerShell 5.1 does not escape them for native commands.
    docker compose exec -T postgres sh -c "pg_dump -U `$POSTGRES_USER -d `$POSTGRES_DB -Fc -f $inContainer"
    if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed; migration aborted.' }
    $entries = (docker compose exec -T postgres pg_restore --list $inContainer | Measure-Object -Line).Lines
    if ($LASTEXITCODE -ne 0 -or $entries -lt 10) { throw 'The backup is not a readable archive; migration aborted.' }
    docker compose cp "postgres:$inContainer" (Join-Path $dir $name) | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not copy the backup out of the container; migration aborted.' }
    docker compose exec -T postgres rm -f $inContainer | Out-Null
} finally { Pop-Location }
Write-Host "Safety backup: .local-run\backups\$name ($entries archive entries). Restore drill: docs/operations/BACKUP_AND_RECOVERY.md"

$runtimeUrl = $env:COURIER_DATABASE_URL
try {
    $env:COURIER_DATABASE_URL = $env:COURIER_MIGRATION_DATABASE_URL           # owner role for Alembic
    Push-Location (Join-Path $script:Root 'backend')
    try { & $script:Py -m alembic upgrade head; if ($LASTEXITCODE -ne 0) { throw 'alembic upgrade failed (the backup above is intact).' } } finally { Pop-Location }
    & $script:Py (Join-Path $script:Root 'scripts\db_roles.py') create --role $script:RuntimeRole --password-env COURIER_APP_DB_PASSWORD
    if ($LASTEXITCODE -ne 0) { throw 'Runtime role provisioning failed.' }
} finally { $env:COURIER_DATABASE_URL = $runtimeUrl }
$head = Test-DatabaseAtHead
Write-Host "Schema: $($head.Message). Runtime role '$($script:RuntimeRole)' provisioned." -ForegroundColor Green
