<# Loads simple KEY=VALUE entries from the ignored local .env without printing values. #>
$ErrorActionPreference = 'Stop'
$envFile = Join-Path (Split-Path -Parent $PSScriptRoot) '.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    throw 'Missing .env. Copy .env.example to .env and set local development values first.'
}
foreach ($line in Get-Content -LiteralPath $envFile) {
    $trimmed = $line.Trim()
    if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
    $separator = $trimmed.IndexOf('=')
    if ($separator -le 0) { continue }
    $key = $trimmed.Substring(0, $separator).Trim()
    $value = $trimmed.Substring($separator + 1).Trim().Trim('"').Trim("'")
    if ($key -notmatch '^[A-Z][A-Z0-9_]*$') { throw "Invalid environment variable name in .env: $key" }
    Set-Item -Path "Env:$key" -Value $value
}
Write-Host 'Local development environment loaded (values were not printed).'
