param(
  [switch]$NoWait,
  [ValidateRange(1, 60)][int]$ShutdownTimeoutSec = 5
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $repoRoot 'scripts\runtime-endpoints.ps1')
$workspaceAvailabilityProbeTimeoutSec = Get-BhmOperatorProbeTimeout -Name 'workspace_availability'
$bhmBaseUrl = Get-BhmRuntimeEndpoint -Name 'bhm_api' -RepoRoot $repoRoot
$startScript = Join-Path $repoRoot 'scripts\start-bhm-authoritative.ps1'
$runtimeRoot = Join-Path $repoRoot '.runtime\bootstrap'
if (-not (Test-Path -LiteralPath $startScript -PathType Leaf)) { throw 'Missing authoritative launcher.' }

try {
  $ready = Invoke-RestMethod -Uri "$bhmBaseUrl/health/ready" -TimeoutSec $workspaceAvailabilityProbeTimeoutSec
  if ($ready.ok -eq $true -and $ready.status -eq 'ready') {
    Write-Output '[INFO] BlackHoleMemory Core is already running.'
    exit 0
  }
} catch {
  # Only the canonical launcher may decide whether to restart a process.
  Write-Verbose 'Readiness unavailable. Delegating startup to the authoritative launcher.'
}

$arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $startScript, '-ShutdownTimeoutSec', [string]$ShutdownTimeoutSec)
if ($NoWait) {
  . (Join-Path $repoRoot 'scripts\bhm-detached.ps1')
  $launcherId = Start-BhmDetachedHidden -FilePath 'powershell.exe' -ArgumentList ($arguments + '-NoWait') `
    -WorkingDirectory $repoRoot -StdoutPath (Join-Path $runtimeRoot 'bhm-stdout.log') `
    -StderrPath (Join-Path $runtimeRoot 'bhm-stderr.log')
  Write-Output "[INFO] BHM launcher started in background (PID $launcherId). Check $bhmBaseUrl/health/ready for readiness."
  exit 0
}

& powershell.exe @arguments
exit $LASTEXITCODE
