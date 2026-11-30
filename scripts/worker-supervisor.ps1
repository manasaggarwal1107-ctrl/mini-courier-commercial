<#
Minimal local process supervisor for scripts/run_worker.py. Started (hidden) by local-up.ps1;
inherits the runtime environment from it. Not meant to be run by hand.

* restarts the worker after an unexpected exit, with back-off 5 s, 10 s, 20 s ... capped at 60 s
  (reset once a run has lasted 2 minutes);
* does NOT restart after exit code 2 (configuration error) or 3 (preflight refused): those need a
  person, and hot-restarting would only hide them. The reason is in .local-run\logs\worker.log and
  .local-run\worker.status;
* graceful stop: local-down.ps1 creates .local-run\worker.stop; the worker (started with
  --stop-file) finishes its current job, releases claimed jobs and exits 0; the supervisor exits.
#>
. (Join-Path $PSScriptRoot 'local-common.ps1')
$log = Join-Path $script:LogDir 'worker.log'
$status = Join-Path $script:RunDir 'worker.status'
function Set-Status([string]$text) { "$text $(Get-Date -Format o)" | Set-Content -LiteralPath $status -Encoding ascii }

$delay = 5
while (-not (Test-Path -LiteralPath $script:StopFile)) {
    if (Test-Path -LiteralPath $log) { Move-Item -LiteralPath $log -Destination "$log.previous" -Force }
    $started = Get-Date
    $p = Start-Process -FilePath $script:Py -WorkingDirectory $script:Root -PassThru -WindowStyle Hidden `
        -ArgumentList @("`"$(Join-Path $script:Root 'scripts\run_worker.py')`"", '--interval', '10', '--stop-file', "`"$($script:StopFile)`"") `
        -RedirectStandardError $log -RedirectStandardOutput "$log.stdout"
    $null = $p.Handle                         # keep a handle so ExitCode is available after exit
    Save-ProcessId 'worker' $p
    Set-Status "running pid=$($p.Id)"
    $p.WaitForExit()
    $code = $p.ExitCode
    Remove-Item -LiteralPath (Get-PidFile 'worker') -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $script:StopFile) { break }
    if ($code -eq 2 -or $code -eq 3) { Set-Status "refused exit=$code (configuration or preflight; see logs\worker.log)"; exit $code }
    if (((Get-Date) - $started).TotalSeconds -ge 120) { $delay = 5 }
    Set-Status "restarting in ${delay}s after exit=$code"
    for ($i = 0; $i -lt $delay -and -not (Test-Path -LiteralPath $script:StopFile); $i++) { Start-Sleep -Seconds 1 }
    $delay = [Math]::Min($delay * 2, 60)
}
Set-Status 'stopped'
