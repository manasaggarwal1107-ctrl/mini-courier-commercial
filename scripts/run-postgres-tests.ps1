<#
Runs the full backend suite against a freshly generated, disposable PostgreSQL
database on the local Compose server, then drops only that database.

Phase 12: migrations run as the owner role; the application under test connects
as a generated least-privilege runtime role (<db>_app: NOSUPERUSER, NOBYPASSRLS,
owns nothing), so Row-Level Security is exercised by every test. Tests that need
to create/drop databases use COURIER_TEST_ADMIN_DATABASE_URL (owner).

  powershell -File scripts\run-postgres-tests.ps1 [extra pytest args]

The development database is never migrated, modified or dropped by this script.
No credential or URL is printed.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
. (Join-Path $PSScriptRoot 'load-dev-env.ps1')
$testUrl = (& $py (Join-Path $PSScriptRoot 'pg_test_db.py') create).Trim()
if ($LASTEXITCODE -ne 0 -or -not $testUrl) { throw 'Could not create the disposable test database.' }
$saved = $env:COURIER_DATABASE_URL
$savedEnv = $env:APP_ENV
$exit = 1
try {
    $env:COURIER_DATABASE_URL = $testUrl
    $env:COURIER_TEST_DATABASE_URL = $testUrl
    $env:APP_ENV = 'test'
    Push-Location (Join-Path $root 'backend')
    try {
        & $py -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) { throw 'Alembic upgrade of the disposable test database failed.' }
    } finally { Pop-Location }
    $appUrl = (& $py (Join-Path $PSScriptRoot 'db_roles.py') provision-test $testUrl).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $appUrl) { throw 'Could not provision the restricted runtime role.' }
    $env:COURIER_TEST_DATABASE_URL = $appUrl
    $env:COURIER_TEST_ADMIN_DATABASE_URL = $testUrl
    $env:COURIER_DATABASE_URL = $appUrl
    Push-Location $root
    try {
        & $py -m pytest backend/tests --basetemp=backend/.pytest-temp @args
        $exit = $LASTEXITCODE
    } finally { Pop-Location }
} finally {
    $env:COURIER_DATABASE_URL = $saved
    $env:APP_ENV = $savedEnv
    Remove-Item Env:COURIER_TEST_DATABASE_URL -ErrorAction SilentlyContinue
    Remove-Item Env:COURIER_TEST_ADMIN_DATABASE_URL -ErrorAction SilentlyContinue
    & $py (Join-Path $PSScriptRoot 'db_roles.py') drop-test-role $testUrl | Out-Null
    & $py (Join-Path $PSScriptRoot 'pg_test_db.py') drop $testUrl
}
exit $exit
