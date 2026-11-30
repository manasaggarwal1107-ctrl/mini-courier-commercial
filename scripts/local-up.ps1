<#
Start the complete product locally at zero cost. Nothing external is contacted.

    powershell -ExecutionPolicy Bypass -File scripts\local-up.ps1            # PostgreSQL + web app + supervised worker
    powershell -ExecutionPolicy Bypass -File scripts\local-up.ps1 -Rebuild   # rebuild frontend\dist first

Prerequisites: Docker Desktop running; .venv created; .env copied from .env.example; and the database
at the migration head with the runtime role provisioned: run scripts\local-migrate.ps1 once (and
again after pulling new migrations). Normal startup NEVER migrates.

What it does:
  * starts only the Compose "postgres" service (data stays in the existing named volume);
  * refuses to start if the schema is not exactly at the migration head;
  * runs the web app and the worker as the RESTRICTED runtime role "courier_app" and refuses to
    start unless row-level security is enforced for it;
  * APP_ENV=development, local proof-of-delivery storage, stable local secrets, and a development
    email outbox (.local-run\outbox) instead of SMTP;
  * waits for /api/v1/health/ready; on any failure it stops whatever it started.
Safe to run repeatedly: if the app is already running it says so and exits.
Stop with scripts\local-down.ps1 (data is always kept).
#>
param([switch]$Rebuild)
. (Join-Path $PSScriptRoot 'local-common.ps1')
Assert-Prerequisites
Import-LocalEnv
Import-RuntimeSecrets

$server = Get-RunningProcess 'server'
if ($server -and (Get-RunningProcess 'supervisor') -and (Test-Http '/api/v1/health/ready') -eq 200) {
    Write-Host "Already running at http://127.0.0.1:$($script:Port) (server pid $($server.Id); worker supervised)."; exit 0
}
# Interrupted start, crash or half-running stack: clear leftovers (stale PID files, orphaned
# server/supervisor/worker) and start cleanly.
Stop-LocalStack | Out-Null
& $script:Py (Join-Path $script:Root 'scripts\local_env.py') port-free --port $script:Port
if ($LASTEXITCODE -ne 0) { throw "Port $($script:Port) is already in use by another program. Set COURIER_LOCAL_PORT to use a different port." }

Start-LocalDatabase
$head = Test-DatabaseAtHead
if (-not $head.Ok) { throw "$($head.Message). Run scripts\local-migrate.ps1 first (it takes a backup before migrating)." }
Write-Host "Schema: $($head.Message)"

if ($Rebuild -or -not (Test-Path (Join-Path $script:Root 'frontend\dist\index.html'))) {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'Node.js/npm is needed to build the frontend.' }
    Push-Location (Join-Path $script:Root 'frontend')
    try { npm run build; if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' } } finally { Pop-Location }
}

# Runtime environment for the app and the worker (inherited by child processes; nothing printed).
$env:APP_ENV = 'development'
$env:COURIER_DATABASE_URL = Get-RuntimeDatabaseUrl
$env:COURIER_PUBLIC_BASE_URL = "http://127.0.0.1:$($script:Port)"
$env:COURIER_OBJECT_STORAGE = 'local_dev'
$env:COURIER_DEV_OUTBOX_DIR = Join-Path $script:RunDir 'outbox'
$env:COURIER_WORKER_HEARTBEAT = Join-Path $script:RunDir 'worker-heartbeat.json'
$env:COURIER_LOG_FORMAT = 'json'
foreach ($v in 'COURIER_SMTP_HOST', 'COURIER_OBJECT_STORAGE_BUCKET', 'COURIER_TEST_DATABASE_URL') { Remove-Item "Env:$v" -ErrorAction SilentlyContinue }

$check = (& $script:Py (Join-Path $script:Root 'scripts\db_roles.py') check --url-env COURIER_DATABASE_URL | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw "Runtime role check failed: $check. Run scripts\local-migrate.ps1 to provision the role." }
Write-Host "Runtime database role: $check"

try {
    Remove-Item -LiteralPath $script:StopFile -ErrorAction SilentlyContinue
    $serverLog = Join-Path $script:LogDir 'server.log'
    if (Test-Path -LiteralPath $serverLog) { Move-Item -LiteralPath $serverLog -Destination "$serverLog.previous" -Force }
    # Background processes are started WITHOUT Start-Process redirection: redirection makes Windows
    # create the child with handle inheritance, so it would keep this console's/pipe's output handles
    # open (a piped "local-up.ps1 | Tee-Object" would then never finish). The server's output goes to
    # files through cmd instead; local-down stops the whole cmd -> python tree.
    $cmdLine = "`"`"$($script:Py)`" -m uvicorn app.main:app --host 127.0.0.1 --port $($script:Port) " +
               "1>`"$(Join-Path $script:LogDir 'server.stdout.log')`" 2>`"$serverLog`"`""
    $server = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList '/d', '/s', '/c', $cmdLine `
        -WorkingDirectory (Join-Path $script:Root 'backend') -PassThru -WindowStyle Hidden
    Save-ProcessId 'server' $server
    $sup = Start-Process -FilePath 'powershell.exe' -PassThru -WindowStyle Hidden `
        -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $PSScriptRoot 'worker-supervisor.ps1')`""
    Save-ProcessId 'supervisor' $sup

    $ready = 0
    for ($i = 0; $i -lt 90; $i++) {
        if ($server.HasExited) { break }
        $ready = Test-Http '/api/v1/health/ready'
        if ($ready -eq 200) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($ready -ne 200) { throw "The app did not become ready (HTTP $ready). See .local-run\logs\server.log" }
    for ($i = 0; $i -lt 30 -and -not (Test-Path $env:COURIER_WORKER_HEARTBEAT); $i++) { Start-Sleep -Seconds 1 }
    if (-not (Get-RunningProcess 'worker') -and -not (Test-Path $env:COURIER_WORKER_HEARTBEAT)) {
        throw 'The worker did not start. See .local-run\worker.status and .local-run\logs\worker.log'
    }
} catch {
    Write-Host 'Startup failed; stopping what was started (data is untouched).' -ForegroundColor Yellow
    Stop-LocalStack | Out-Null
    throw
}
Write-Host "Mini Courier is running at http://127.0.0.1:$($script:Port)  (ready; worker supervised; RLS enforced)" -ForegroundColor Green
Write-Host 'Status: scripts\local-status.ps1   Demo data: scripts\local-demo.ps1   Stop: scripts\local-down.ps1'
