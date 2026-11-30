<#
Load the synthetic demonstration data into the RUNNING local app (start it with local-up.ps1).

    powershell -ExecutionPolicy Bypass -File scripts\local-demo.ps1

* Idempotent: re-running creates nothing new (each record is looked up first) and changes no
  existing non-demo data. Demo records are labelled "Demo ... (synthetic)" and use the reserved
  domain demo.mini-courier.test.
* Runs scripts\local_demo.py through the HTTP API (real auth, RBAC and RLS), then grants
  platform-admin to platform@demo.mini-courier.test with scripts\platform_admin.py (owner role,
  loopback database only) and re-runs the read-only platform check.
* Demo password: COURIER_DEMO_PASSWORD if set, otherwise the documented demo-only default
  (docs/development/LOCAL_DEMONSTRATION_GUIDE.md). Never printed.
#>
. (Join-Path $PSScriptRoot 'local-common.ps1')
Assert-Prerequisites
Import-LocalEnv
if ((Test-Http '/api/v1/health/ready') -ne 200) { throw "The local app is not running at http://127.0.0.1:$($script:Port). Run scripts\local-up.ps1 first." }
$env:COURIER_DEV_OUTBOX_DIR = Join-Path $script:RunDir 'outbox'
$base = "http://127.0.0.1:$($script:Port)"
$report = Join-Path $script:RunDir 'demo-report.json'

& $script:Py (Join-Path $script:Root 'scripts\local_demo.py') --base-url $base --report $report
if ($LASTEXITCODE -ne 0) { throw 'The demo seed did not complete (see the message above). Nothing was deleted.' }

$state = Get-Content $report -Raw | ConvertFrom-Json
if (-not $state.platform_admin) {
    $runtimeUrl = $env:COURIER_DATABASE_URL
    try {
        $env:COURIER_DATABASE_URL = $env:COURIER_MIGRATION_DATABASE_URL       # owner role; loopback enforced by the CLI
        & $script:Py (Join-Path $script:Root 'scripts\platform_admin.py') grant-admin --email 'platform@demo.mini-courier.test'
        if ($LASTEXITCODE -ne 0) { throw 'Granting platform-admin to the demo operator failed.' }
    } finally { $env:COURIER_DATABASE_URL = $runtimeUrl }
    $env:COURIER_DEMO_PLATFORM_GRANT = '1'
    & $script:Py (Join-Path $script:Root 'scripts\local_demo.py') --base-url $base --report $report
    if ($LASTEXITCODE -ne 0) { throw 'The demo verification pass failed.' }
}
Write-Host "Demo summary (no secrets): .local-run\demo-report.json   Emails captured locally: .local-run\outbox\" -ForegroundColor Green
