<# Runs the backend suite with the pinned, repository-local test environment. #>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root 'backend'
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw 'Create the root .venv with Python 3.12 (preferred), 3.13, or 3.14 as documented in docs/development/LOCAL_DEVELOPMENT.md.' }
$lock = Join-Path $backend 'requirements.lock'
$stamp = Join-Path (Join-Path $root '.venv') '.test-deps-installed'
if (-not (Test-Path $stamp) -or (Get-Item $lock).LastWriteTime -gt (Get-Item $stamp).LastWriteTime) {
    & $py -m pip install --disable-pip-version-check -q -r $lock
    if ($LASTEXITCODE -ne 0) { throw 'Pinned test dependency installation failed.' }
    New-Item -ItemType File -Force $stamp | Out-Null
}
Push-Location $root
try { & $py -m pytest backend/tests -q --basetemp=backend/.pytest-temp } finally { Pop-Location }
exit $LASTEXITCODE
