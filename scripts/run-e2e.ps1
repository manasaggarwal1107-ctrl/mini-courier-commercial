<#
Runs the Playwright browser tests against a freshly migrated, disposable PostgreSQL
database on the local Compose server, then stops the server and drops only that database.

  powershell -File scripts\run-e2e.ps1 [extra playwright args]

Runs every Playwright project (desktop Chromium, Firefox, WebKit; Pixel 7 and iPhone 14
profiles) after `npx playwright install chromium firefox webkit`; pass `--project chromium`
to limit. The server runs as a generated least-privilege DB role. Tests create their own accounts.
The development database is never touched. No credential or URL is printed.
#>
$ErrorActionPreference = 'Stop'
$extra = @($args)
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
. (Join-Path $PSScriptRoot 'load-dev-env.ps1')
$port = if ($env:E2E_PORT) { $env:E2E_PORT } else { '8031' }
$testUrl = (& $py (Join-Path $PSScriptRoot 'pg_test_db.py') create).Trim()
if ($LASTEXITCODE -ne 0 -or -not $testUrl) { throw 'Could not create the disposable test database.' }
$saved = @{ url = $env:COURIER_DATABASE_URL; env = $env:APP_ENV }
$server = $null
$exit = 1
try {
    $env:COURIER_DATABASE_URL = $testUrl
    $env:APP_ENV = 'test'
    Push-Location (Join-Path $root 'backend')
    try {
        & $py -m alembic upgrade head | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Alembic upgrade of the disposable test database failed.' }
    } finally { Pop-Location }
    # Phase 12: the server under test connects as the least-privilege runtime role (RLS enforced).
    $appUrl = (& $py (Join-Path $PSScriptRoot 'db_roles.py') provision-test $testUrl).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $appUrl) { throw 'Could not provision the restricted runtime role.' }
    $env:COURIER_DATABASE_URL = $appUrl
    # Many accounts are registered from 127.0.0.1; scale limits (honoured ONLY when APP_ENV=test).
    $env:COURIER_TEST_RATE_LIMIT_MULTIPLIER = '50'
    $log = Join-Path ([System.IO.Path]::GetTempPath()) "mini-courier-e2e-$port.log"
    $server = Start-Process -FilePath $py -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', $port `
        -WorkingDirectory (Join-Path $root 'backend') -PassThru -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        try { if ((Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/api/v1/health/ready" -TimeoutSec 2).StatusCode -eq 200) { $ready = $true; break } } catch { }
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw "Server did not become ready (see $log.err)" }
    $env:E2E_BASE_URL = "http://127.0.0.1:$port"
    Push-Location (Join-Path $root 'frontend')
    try {
        & npx playwright test @extra
        $exit = $LASTEXITCODE
    } finally { Pop-Location }
} finally {
    if ($server -and -not $server.HasExited) { Stop-Process -Id $server.Id -Force }
    $env:COURIER_DATABASE_URL = $saved.url
    $env:APP_ENV = $saved.env
    Remove-Item Env:E2E_BASE_URL -ErrorAction SilentlyContinue
    Remove-Item Env:COURIER_TEST_RATE_LIMIT_MULTIPLIER -ErrorAction SilentlyContinue
    & $py (Join-Path $PSScriptRoot 'db_roles.py') drop-test-role $testUrl | Out-Null
    & $py (Join-Path $PSScriptRoot 'pg_test_db.py') drop $testUrl
}
exit $exit
