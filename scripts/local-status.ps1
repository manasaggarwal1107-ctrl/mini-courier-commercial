<#
Health of the local environment: processes, liveness/readiness, worker heartbeat and supervisor
state, schema revision and runtime-role RLS enforcement. Read-only. Exit 0 when everything is healthy.

    powershell -ExecutionPolicy Bypass -File scripts\local-status.ps1
#>
. (Join-Path $PSScriptRoot 'local-common.ps1')
Assert-Prerequisites
Import-LocalEnv
Import-RuntimeSecrets
$healthy = $true
foreach ($name in 'server', 'supervisor', 'worker') {
    $p = Get-RunningProcess $name
    if (-not $p) { $healthy = $false }
    '{0,-11} {1}' -f $name, $(if ($p) { "running (pid $($p.Id))" } else { 'not running' })
}
$live = Test-Http '/api/v1/health/live'; $ready = Test-Http '/api/v1/health/ready'
if ($live -ne 200 -or $ready -ne 200) { $healthy = $false }
'{0,-11} {1}' -f 'live', $live
'{0,-11} {1}' -f 'ready', $ready
$status = Join-Path $script:RunDir 'worker.status'
'{0,-11} {1}' -f 'supervisor', $(if (Test-Path $status) { (Get-Content $status -Raw).Trim() } else { 'no status' })
$env:COURIER_WORKER_HEARTBEAT = Join-Path $script:RunDir 'worker-heartbeat.json'
$hb = (& $script:Py (Join-Path $script:Root 'scripts\run_worker.py') --health | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { $healthy = $false }
'{0,-11} {1}' -f 'heartbeat', $hb
$head = Test-DatabaseAtHead
if (-not $head.Ok) { $healthy = $false }
'{0,-11} {1}' -f 'schema', $head.Message
$env:COURIER_DATABASE_URL = Get-RuntimeDatabaseUrl
$role = (& $script:Py (Join-Path $script:Root 'scripts\db_roles.py') check --url-env COURIER_DATABASE_URL | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { $healthy = $false }
'{0,-11} {1}' -f 'db role', $role
$outbox = Join-Path $script:RunDir 'outbox'
'{0,-11} {1}' -f 'outbox', $(if (Test-Path $outbox) { "$((Get-ChildItem $outbox -Filter *.eml).Count) message(s) in .local-run\outbox (not delivered)" } else { 'empty' })
if ($healthy) { Write-Host 'Overall: healthy' -ForegroundColor Green; exit 0 }
Write-Host 'Overall: NOT healthy (see above; logs in .local-run\logs)' -ForegroundColor Yellow
exit 1
