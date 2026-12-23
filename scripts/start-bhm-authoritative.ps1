param(
  [switch]$NoWait,
  [switch]$ProbeOnly,
  [switch]$ForceRestart,
  [switch]$StopOnly,
  [switch]$SkipProjectionRecovery,
  [switch]$SemanticFusion,
  [string]$BaseUrl = '',
  # Matches the SQLite storage startup budget and desktop launcher contract.
  [ValidateRange(5, 300)][int]$TimeoutSec = 120,
  [ValidateRange(5, 300)][int]$QdrantTimeoutSec = 120,
  [ValidateRange(1, 10)][int]$PollSeconds = 1,
  [ValidateRange(1, 60)][int]$ShutdownTimeoutSec = 5
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$adoptedUserEnvironmentNames = [System.Collections.Generic.List[string]]::new()
$workspaceRoot = if ($env:GITHUB_WORKSPACE) { $env:GITHUB_WORKSPACE } else { (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path }
$ecpaResolver = Join-Path $workspaceRoot 'workspace\control\scripts\shared\Read-ECPAConfig.ps1'
if (Test-Path -LiteralPath $ecpaResolver -PathType Leaf) {
  try {
    $ecpa = & pwsh -NoProfile -NonInteractive -File $ecpaResolver -AsJson -IncludeApiKey | ConvertFrom-Json
    if ([string]$ecpa.model -cne 'gpt-6-luna' -or [string]::IsNullOrWhiteSpace([string]$ecpa.api_key)) { throw 'central ECPA config is not ready' }
    foreach ($pair in @{
      BHM_LLM_TIER = 'paid'; BHM_PAID_LLM_BASE_URL = [string]$ecpa.base_url; BHM_PAID_LLM_MODEL = 'gpt-6-luna'; BHM_PAID_LLM_API_KEY = [string]$ecpa.api_key
    }.GetEnumerator()) { [Environment]::SetEnvironmentVariable($pair.Key, $pair.Value, 'Process'); Set-Item -Path "Env:$($pair.Key)" -Value $pair.Value }
  } catch { throw 'Trusted ECPA paid configuration is unavailable; BHM refuses to start.' }
}
foreach ($name in @(
    'BHM_MEM0_EMBEDDING_MODEL',
    'BHM_MEM0_EMBEDDING_DIMS',
    'BHM_MEM0_OPENAI_BASE_URL',
    'BHM_SEARCH_INCLUDE_GLOBAL',
    'BHM_LLM_RERANK',
    'BHM_LLM_RERANK_BASE_URL',
    'BHM_LLM_RERANK_MODEL',
    'BHM_LLM_RERANK_SKIP_GAP',
    'BHM_ANSWERABILITY_RERANK_RESCUE_SCORE',
    'BHM_WRITE_DOC2QUERY',
    'BHM_WRITE_DEDUP',
    'BHM_EXACT_IDENTIFIER_RETRIEVAL',
    'BHM_CHECKPOINT_PROTECT_RANK',
    'BHM_LLM_TIER',
    'BHM_PAID_LLM_BASE_URL',
    'BHM_PAID_LLM_MODEL',
    'BHM_PAID_LLM_API_KEY',
    'BHM_PAID_RERANK',
    'BHM_LLM_RERANK_TIMEOUT_S'
  )) {
  if ([string]::IsNullOrWhiteSpace([string][Environment]::GetEnvironmentVariable($name, 'Process'))) {
    $userValue = [string][Environment]::GetEnvironmentVariable($name, 'User')
    if (-not [string]::IsNullOrWhiteSpace($userValue)) {
      [Environment]::SetEnvironmentVariable($name, $userValue.Trim(), 'Process')
      Set-Item -Path "Env:$name" -Value $userValue.Trim()
      $adoptedUserEnvironmentNames.Add($name)
    }
  }
}
if ($adoptedUserEnvironmentNames.Count -gt 0) {
  Write-Host ($adoptedUserEnvironmentNames -join ' ')
}
$repoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $repoRoot 'scripts\runtime-endpoints.ps1')
. (Join-Path $repoRoot 'scripts\bhm-caller-credential.ps1')
$localLlmModelsProbeTimeoutSec = Get-BhmOperatorProbeTimeout -Name 'local_llm_models'
$authoritativeHealthProbeTimeoutSec = Get-BhmOperatorProbeTimeout -Name 'authoritative_health'
$authoritativeReadyProbeTimeoutSec = Get-BhmOperatorProbeTimeout -Name 'authoritative_ready'
$apiParts = Get-BhmRuntimeEndpointParts -Name 'bhm_api' -RepoRoot $repoRoot
$lmStudioParts = Get-BhmRuntimeEndpointParts -Name 'lm_studio' -RepoRoot $repoRoot
$lmStudioUrl = Get-BhmRuntimeEndpoint -Name 'lm_studio' -RepoRoot $repoRoot
if ([string]::IsNullOrWhiteSpace($BaseUrl)) { $BaseUrl = Get-BhmRuntimeEndpoint -Name 'bhm_api' -RepoRoot $repoRoot }
$env:BHM_HOST = if ($env:BHM_HOST) { $env:BHM_HOST } else { $apiParts.Host }
$env:BHM_PORT = if ($env:BHM_PORT) { $env:BHM_PORT } else { [string]$apiParts.Port }
Assert-BhmApiLoopbackHost -HostName ([string]$env:BHM_HOST)

function Set-AuthoritativeEnvironment {
  $env:BHM_MEMORY_STORE_MODE = "sqlite-authoritative"
  $env:BHM_QDRANT_REQUIRED_FOR_CORE = "false"
  $env:BHM_FALLBACK_MODE = "explicit"
  $env:BHM_PROJECTION_WORKER_ENABLED = "false"
  # Semantic rescue keeps paraphrased questions answerable (held-out eval 2026-11-02: pass@3 5% -> 37.5% with abstain on).
  if (-not $env:BHM_ANSWERABILITY_SEMANTIC_RESCUE_SCORE) { $env:BHM_ANSWERABILITY_SEMANTIC_RESCUE_SCORE = "0.70" }
  if (-not $env:BHM_ANSWERABILITY_SEMANTIC_RESCUE_RANK) { $env:BHM_ANSWERABILITY_SEMANTIC_RESCUE_RANK = "3" }
  $env:BHM_MEMORY_STORE_PARITY_CONFIRMED = "true"
  $env:BHM_MEMORY_STORE_WRITER_OFFLINE_CONFIRMED = "true"
  # WL-300.1 added the capability marker through an additive, verified SQLite
  # migration. The API verifies that marker at every typed boundary, so a
  # stale or restored database fails closed instead of accepting typed intent.
  $env:BHM_TYPED_MEMORY_CONTRACT_ENABLED = "true"
  # Typed Qdrant pushdown needs a separate parity proof. SQLite post-filtering
  # remains authoritative until that evidence has been explicitly recorded.
  $env:BHM_TYPED_MEMORY_PROJECTION_READY = "false"
  if ([string]::IsNullOrWhiteSpace([string]$env:BHM_STORAGE_STARTUP_TIMEOUT_SECONDS)) {
    $env:BHM_STORAGE_STARTUP_TIMEOUT_SECONDS = "120"
  }
  Resolve-LocalLmStudioEndpoint
}

function Set-AuthoritativeSourceIdentity {
  $revision = (& git -C $repoRoot rev-parse --verify HEAD 2>$null).Trim().ToLowerInvariant()
  if ($LASTEXITCODE -ne 0 -or $revision -notmatch '^[0-9a-f]{40}$') {
    throw 'authoritative launcher requires a resolved Git revision'
  }
  $dirty = @(& git -C $repoRoot status --porcelain 2>$null)
  if ($LASTEXITCODE -ne 0) {
    throw 'authoritative launcher cannot verify Git worktree state'
  }
  if ($dirty.Count -ne 0) {
    throw 'authoritative launcher refuses an identity attestation from a dirty tracked worktree'
  }
  $env:BHM_SOURCE_REVISION = $revision
  $env:BHM_SOURCE_DIRTY = 'false'
}

function Get-ConfiguredOpenAiBaseUrl {
  if ($env:OPENAI_BASE_URL) {
    return $env:OPENAI_BASE_URL.Trim().TrimEnd('/')
  }

  $envPath = Join-Path $HOME '.bhm\.env'
  if (-not (Test-Path -LiteralPath $envPath)) {
    return ''
  }

  foreach ($line in Get-Content -LiteralPath $envPath -ErrorAction SilentlyContinue) {
    $trimmed = $line.Trim()
    if (-not $trimmed -or $trimmed.StartsWith('#') -or $trimmed.IndexOf('=') -lt 1) {
      continue
    }
    $parts = $trimmed.Split('=', 2)
    if ($parts[0].Trim() -eq 'OPENAI_BASE_URL') {
      return $parts[1].Split('#', 2)[0].Trim().TrimEnd('/')
    }
  }
  return ''
}

function Test-OpenAiBaseUrl {
  param([Parameter(Mandatory = $true)][string]$BaseUrl)

  try {
    $response = Invoke-WebRequest -UseBasicParsing -Uri "$($BaseUrl.TrimEnd('/'))/models" -TimeoutSec $localLlmModelsProbeTimeoutSec
    return [int]$response.StatusCode -eq 200
  } catch {
    return $false
  }
}

function Resolve-LocalLmStudioEndpoint {
  $configured = Get-ConfiguredOpenAiBaseUrl
  $loopback = $lmStudioUrl

  # The shared ~/.bhm/.env may retain the Docker-host address from a prior
  # container layout. BHM's authoritative service is a Windows process, so
  # prefer LM Studio's loopback only when that exact stale local value is in
  # use and the loopback API is live. Explicit remote/custom endpoints remain
  # untouched.
  if ($configured -match ('^https?://172\.18\.0\.1:' + $lmStudioParts.Port + '/v1/?$') -and
      (Test-OpenAiBaseUrl -BaseUrl $loopback)) {
    $env:OPENAI_BASE_URL = $loopback
    $env:BHM_MEM0_OPENAI_BASE_URL = $loopback
  }
  # A global OPENAI_BASE_URL belongs to other tools (a chat proxy has no
  # /embeddings); memory embeddings move only on the BHM-scoped override.
  if ([string]::IsNullOrWhiteSpace([string]$env:BHM_MEM0_OPENAI_BASE_URL)) {
    $env:BHM_MEM0_OPENAI_BASE_URL = $loopback
  }
}

function Get-BhmProcesses {
  try {
    @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.Name -eq 'python.exe' -and
        $_.CommandLine -match 'uvicorn' -and
        $_.CommandLine -match 'blackholememm?ory\.app:app'
      })
  } catch {
    # A normal operator token may not have CIM process-inspection rights.
    # Listener ownership remains the authoritative bounded fallback; do not
    # turn a permissions limitation into a launcher failure.
    @()
  }
}

function Start-BhmDetachedHidden {
  param(
    [Parameter(Mandatory = $true)][string]$FilePath,
    [Parameter(Mandatory = $true)][string[]]$ArgumentList,
    [Parameter(Mandatory = $true)][string]$WorkingDirectory,
    [Parameter(Mandatory = $true)][string]$StdoutPath,
    [Parameter(Mandatory = $true)][string]$StderrPath
  )

  # Keep the detached service hidden while retaining stdout/stderr for
  # postmortem diagnosis.  The launcher telemetry log records request-level
  # failures, while these two files capture uvicorn and application tracebacks.
  # Start-Process handles the inherited environment correctly on the supported
  # Windows launcher path and supports redirection without exposing secrets.
  $stdoutParent = Split-Path -Parent $StdoutPath
  $stderrParent = Split-Path -Parent $StderrPath
  if ($stdoutParent) { New-Item -ItemType Directory -Force -Path $stdoutParent | Out-Null }
  if ($stderrParent -and $stderrParent -ne $stdoutParent) { New-Item -ItemType Directory -Force -Path $stderrParent | Out-Null }
  $argumentString = (($ArgumentList | ForEach-Object {
      if ($_ -match '[\s"]') { '"' + $_.Replace('"', '\\"') + '"' } else { $_ }
    }) -join ' ')
  Start-Process -FilePath $FilePath `
    -ArgumentList $argumentString `
    -WorkingDirectory $WorkingDirectory `
    -WindowStyle Hidden `
    -RedirectStandardOutput $StdoutPath `
    -RedirectStandardError $StderrPath | Out-Null
}

function Get-BhmListeningProcessIds {
  $ids = @()
  $matches = netstat -ano | Select-String ([regex]::Escape("$($apiParts.Host):$($apiParts.Port)"))
  foreach ($line in $matches) {
    $parts = ($line.ToString() -split '\s+') | Where-Object { $_ }
    if ($parts.Length -lt 5 -or $parts[0] -ne 'TCP' -or
        $parts[1] -ne "$($apiParts.Host):$($apiParts.Port)" -or $parts[3] -ne 'LISTENING') {
      continue
    }
    $listenerPid = 0
    if ([int]::TryParse($parts[4], [ref]$listenerPid) -and $listenerPid -gt 0) {
      $ids += $listenerPid
    }
  }
  @($ids | Sort-Object -Unique)
}

function Stop-BhmProcesses {
  $processes = @(Get-BhmProcesses)
  $knownIds = @($processes | ForEach-Object { [int]$_.ProcessId })
  foreach ($proc in $processes) {
    Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
  }
  # The API port is the authoritative fallback when CIM process inspection is
  # unavailable (common for a non-elevated post-reboot launcher).  Do not
  # require the listener PID to appear in the CIM result, or stale processes
  # will survive and the next bind will fail.
  $listenerIds = @(Get-BhmListeningProcessIds)
  foreach ($listenerId in $listenerIds) {
    Stop-Process -Id ([int]$listenerId) -Force -ErrorAction SilentlyContinue
  }
  $knownIds = @($knownIds + $listenerIds | Sort-Object -Unique)
  $deadline = [DateTime]::UtcNow.AddSeconds($ShutdownTimeoutSec)
  do {
    $remaining = @($knownIds | Where-Object {
        try { $null -ne (Get-Process -Id $_ -ErrorAction Stop) } catch { $false }
      })
    if ($remaining.Count -eq 0) { return }
    Start-Sleep -Milliseconds 250
  } while ([DateTime]::UtcNow -lt $deadline)
  foreach ($processId in $remaining) {
    Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
  }
  $retryDeadline = [DateTime]::UtcNow.AddSeconds($ShutdownTimeoutSec)
  do {
    $remaining = @($remaining | Where-Object {
        try { $null -ne (Get-Process -Id $_ -ErrorAction Stop) } catch { $false }
      })
    if ($remaining.Count -eq 0) { return }
    Start-Sleep -Milliseconds 250
  } while ([DateTime]::UtcNow -lt $retryDeadline)
  throw "BHM process cleanup exceeded bounded shutdown deadline of $ShutdownTimeoutSec seconds. Remaining PIDs: $($remaining -join ', ')"
}

function Stop-ProjectionSidecar {
  $sidecarScript = Join-Path $repoRoot 'scripts\start-bhm-projection-sidecar.ps1'
  if (-not (Test-Path -LiteralPath $sidecarScript)) { return }
  try {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $sidecarScript -Action Stop -NoWait | Out-Null
  } catch {
    Write-Warning "Projection sidecar stop failed; continuing API lifecycle: $($_.Exception.Message)"
  }
}

function Start-ProjectionSidecar {
  $sidecarScript = Join-Path $repoRoot 'scripts\start-bhm-projection-sidecar.ps1'
  if (-not (Test-Path -LiteralPath $sidecarScript)) { return }
  try {
    # The sidecar owns only SQLite-outbox -> Qdrant projection work.  It has
    # its own bounded retry/backoff contract, so it remains safe to launch
    # while Qdrant recovery is intentionally skipped by the UI launcher. Do
    # not invoke its PowerShell host synchronously: on Windows its worker can
    # inherit the bootstrap stdout pipe and keep the API start transaction
    # alive until the GUI's deadline, which then kills an otherwise-ready API.
    $sidecarLogRoot = Join-Path $repoRoot '.runtime\bootstrap'
    $sidecarStdout = Join-Path $sidecarLogRoot 'projection-sidecar.launcher.stdout.log'
    $sidecarStderr = Join-Path $sidecarLogRoot 'projection-sidecar.launcher.stderr.log'
    New-Item -ItemType Directory -Force -Path $sidecarLogRoot | Out-Null
    Start-Process -FilePath 'powershell.exe' `
      -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $sidecarScript, '-Action', 'Start', '-NoWait') `
      -WorkingDirectory $repoRoot -WindowStyle Hidden `
      -RedirectStandardOutput $sidecarStdout `
      -RedirectStandardError $sidecarStderr | Out-Null
  } catch {
    Write-Warning "Projection sidecar start failed; BHM core remains authoritative: $($_.Exception.Message)"
  }
}

function Get-BhmCallerToken {
  foreach ($target in @('Process', 'User')) {
    $value = [Environment]::GetEnvironmentVariable('BHM_CALLER_TOKEN', $target)
    if (-not [string]::IsNullOrWhiteSpace($value)) {
      return $value.Trim()
    }
  }

  $userProfile = [Environment]::GetFolderPath('UserProfile')
  $envPath = Join-Path $userProfile '.bhm\.env'
  if (-not (Test-Path -LiteralPath $envPath)) {
    return ''
  }
  foreach ($line in Get-Content -LiteralPath $envPath -ErrorAction SilentlyContinue) {
    $trimmed = $line.Trim()
    if (-not $trimmed -or $trimmed.StartsWith('#') -or $trimmed.IndexOf('=') -lt 1) {
      continue
    }
    $parts = $trimmed.Split('=', 2)
    if ($parts[0].Trim() -ne 'BHM_CALLER_TOKEN') {
      continue
    }
    $value = $parts[1].Split('#', 2)[0].Trim().Trim('"').Trim("'")
    if ($value) {
      return $value
    }
  }
  return ''
}

function Get-BhmCallerHeaders {
  $token = Get-BhmCallerToken
  if ([string]::IsNullOrWhiteSpace($token)) {
    return @{}
  }
  return @{
    Authorization = "Bearer $token"
    'X-BHM-Caller-Surface' = 'authoritative-launcher'
  }
}

function Get-ContractSnapshot {
  param(
    [string]$BaseUrl = '',
    [ValidateRange(1, 60)][int]$ProbeTimeoutSec = $authoritativeHealthProbeTimeoutSec
  )

  if ([string]::IsNullOrWhiteSpace($BaseUrl)) { $BaseUrl = Get-BhmRuntimeEndpoint -Name 'bhm_api' -RepoRoot $repoRoot }

  try {
    # The health/cutover surfaces can legitimately take a few seconds on a
    # cold Windows/Qdrant start. Keep the probe bounded, but do not turn a
    # healthy slow response into a false launcher failure.
    $headers = Get-BhmCallerHeaders
    if ($headers.Count -eq 0) {
      throw 'BHM_CALLER_TOKEN is unavailable for protected readiness probes.'
    }
    $health = Invoke-RestMethod -UseBasicParsing -Uri "$BaseUrl/bhm/health" -Headers $headers -TimeoutSec $ProbeTimeoutSec
    $cutover = Invoke-RestMethod -UseBasicParsing -Uri "$BaseUrl/health/cutover" -Headers $headers -TimeoutSec $ProbeTimeoutSec
    $projectionStatus = [string]$cutover.mem0.status
    $projectionStatusAllowed = @('projection-only', 'degraded') -contains $projectionStatus
    return [pscustomobject]@{
      reachable = $true
      authoritative = (
        (@('healthy', 'degraded') -contains $health.status) -and
        $health.memory_store.backend -eq 'sqlite-authoritative' -and
        [bool]$health.memory_store.ready -and
        [bool]$health.memory_store.parity_confirmed -and
        [bool]$health.memory_store.writer_offline_confirmed -and
        [bool]$cutover.ok -and
        -not [bool]$cutover.projection.required_for_core -and
        $projectionStatusAllowed -and
        -not [bool]$cutover.mem0.direct_vector_writes -and
        -not [bool]$health.memory_store.projection_worker.enabled
      )
      health = $health
      cutover = $cutover
      error = ''
    }
  } catch {
    return [pscustomobject]@{
      reachable = $false
      authoritative = $false
      health = $null
      cutover = $null
      error = $_.Exception.Message
    }
  }
}

function Wait-Authoritative {
  param(
    [Parameter(Mandatory = $true)][string]$BaseUrl,
    [Parameter(Mandatory = $true)][int]$TimeoutSeconds,
    [Parameter(Mandatory = $true)][int]$PollIntervalSeconds
  )

  $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
  $last = $null
  while ([DateTime]::UtcNow -lt $deadline) {
    $remainingSeconds = [Math]::Floor(($deadline - [DateTime]::UtcNow).TotalSeconds)
    if ($remainingSeconds -lt 1) { break }
    $readyProbeTimeoutSec = [Math]::Min($authoritativeReadyProbeTimeoutSec, [int]$remainingSeconds)
    $ready = $false
    try {
      $readyResponse = Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/health/ready" -TimeoutSec $readyProbeTimeoutSec
      $ready = [int]$readyResponse.StatusCode -eq 200
    } catch {
      $ready = $false
    }
    $remainingSeconds = [Math]::Floor(($deadline - [DateTime]::UtcNow).TotalSeconds)
    if ($remainingSeconds -lt 1) { break }
    $contractProbeTimeoutSec = [Math]::Min($authoritativeHealthProbeTimeoutSec, [int]$remainingSeconds)
    $last = Get-ContractSnapshot -BaseUrl $BaseUrl -ProbeTimeoutSec $contractProbeTimeoutSec
    if ($ready -and $last.authoritative) {
      return [pscustomobject]@{ ok = $true; ready = $true; snapshot = $last; error = '' }
    }
    Start-Sleep -Seconds $PollIntervalSeconds
  }
  [pscustomobject]@{
    ok = $false
    ready = $false
    snapshot = $last
    error = if ($null -ne $last -and $last.error) { $last.error } else { 'authoritative readiness timeout' }
  }
}

if ($StopOnly) {
  Stop-ProjectionSidecar
  Stop-BhmProcesses
  [pscustomobject]@{
    ok = $true
    action = 'stopped-authoritative'
    mode = 'sqlite-authoritative'
    ready = $false
    worker_enabled = $false
  } | ConvertTo-Json -Depth 4
  exit 0
}
$adminCapability = Initialize-BhmAdminCapability
Write-Host "[INFO] BHM admin capability ready: source=$($adminCapability.source) length=$($adminCapability.length)"
Set-AuthoritativeSourceIdentity
Set-AuthoritativeEnvironment
$initial = Get-ContractSnapshot -BaseUrl $BaseUrl
if ($ProbeOnly) {
  [pscustomobject]@{
    ok = [bool]$initial.authoritative
    action = 'probe-only'
    mode = 'sqlite-authoritative'
    reachable = [bool]$initial.reachable
    ready = [bool]$initial.authoritative
    error = $initial.error
  } | ConvertTo-Json -Depth 4
  if ($initial.authoritative) { exit 0 }
  exit 1
}
if ($ForceRestart -and $initial.reachable) {
  Stop-ProjectionSidecar
  Stop-BhmProcesses
  Start-Sleep -Seconds 2
  $initial = Get-ContractSnapshot -BaseUrl $BaseUrl
}
if ($initial.authoritative) {
  Start-ProjectionSidecar
  [pscustomobject]@{
    ok = $true
    action = 'already-authoritative'
    mode = 'sqlite-authoritative'
    ready = $true
    worker_enabled = $false
  } | ConvertTo-Json -Depth 4
  exit 0
}

Stop-ProjectionSidecar
if (@(Get-BhmProcesses).Count -gt 0) {
  Stop-BhmProcesses
  Start-Sleep -Seconds 2
}

$serviceScript = Join-Path $repoRoot 'scripts\run-service.ps1'
$qdrantScript = Join-Path $repoRoot 'scripts\start-qdrant.ps1'
$runtimeInitializer = Join-Path $repoRoot 'scripts\initialize-bhm-runtime.py'
$requiredScripts = @($serviceScript)
if (-not $SkipProjectionRecovery) {
  $requiredScripts += $qdrantScript
}
foreach ($requiredScript in $requiredScripts) {
  if (-not (Test-Path -LiteralPath $requiredScript)) {
    throw "Missing startup script: $requiredScript"
  }
}
if (-not (Test-Path -LiteralPath $runtimeInitializer)) {
  throw "Missing runtime initializer: $runtimeInitializer"
}

$pythonPath = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
  $pythonCommand = Get-Command python -ErrorAction Stop
  $pythonPath = $pythonCommand.Source
}
$runtimeRoot = Join-Path $repoRoot '.runtime'
$initializerOutput = @(& $pythonPath $runtimeInitializer --runtime-dir $runtimeRoot 2>&1)
if ($LASTEXITCODE -ne 0) {
  throw "Authoritative runtime initialization failed: $($initializerOutput -join [Environment]::NewLine)"
}

$runtimeRoot = Join-Path $repoRoot '.runtime\bootstrap'
$serviceStdout = Join-Path $runtimeRoot 'authoritative-service-stdout.log'
$serviceStderr = Join-Path $runtimeRoot 'authoritative-service-stderr.log'
$qdrantStdout = Join-Path $runtimeRoot 'authoritative-qdrant-stdout.log'
$qdrantStderr = Join-Path $runtimeRoot 'authoritative-qdrant-stderr.log'
New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null
Start-BhmDetachedHidden -FilePath 'powershell.exe' `
  -ArgumentList (@('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $serviceScript, '-SkipInstall', '-Authoritative') + $(if ($SemanticFusion) { @('-SemanticFusion') } else { @() })) `
  -WorkingDirectory $repoRoot -StdoutPath $serviceStdout -StderrPath $serviceStderr
if ($NoWait) {
  Start-ProjectionSidecar
  [pscustomobject]@{
    ok = $true
    action = 'spawned'
    mode = 'sqlite-authoritative'
    ready = $false
    worker_enabled = $false
  } | ConvertTo-Json -Depth 4
  exit 0
}

$result = Wait-Authoritative -BaseUrl $BaseUrl -TimeoutSeconds $TimeoutSec -PollIntervalSeconds $PollSeconds
if (-not $result.ok) {
  Stop-ProjectionSidecar
  Stop-BhmProcesses
  [pscustomobject]@{
    ok = $false
    action = 'rolled-back'
    mode = 'sqlite-authoritative'
    ready = $false
    error = $result.error
  } | ConvertTo-Json -Depth 4
  exit 1
}

# Qdrant is a rebuildable projection. Attempt recovery after the SQLite core
# is live, but never roll the authoritative API back when Docker is absent.
if (-not $SkipProjectionRecovery) {
  $qdrantOutput = @(& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $qdrantScript -TimeoutSec $QdrantTimeoutSec 2>&1)
  if ($LASTEXITCODE -ne 0) {
    $qdrantOutput | Set-Content -LiteralPath $qdrantStderr -Encoding UTF8
    Write-Warning "Qdrant projection recovery is pending; BHM core remains ready."
  } else {
    $qdrantOutput | Set-Content -LiteralPath $qdrantStdout -Encoding UTF8
  }

}

# `-SkipProjectionRecovery` skips the potentially expensive Docker/Qdrant
# recovery attempt only. The separate sidecar must still start: it drains the
# authoritative SQLite outbox when Qdrant is available and boundedly backs off
# when it is not, preventing a healthy core from accumulating projection work.
Start-ProjectionSidecar

[pscustomobject]@{
  ok = $true
  action = 'started-authoritative'
  mode = 'sqlite-authoritative'
  ready = $true
  worker_enabled = $false
  cutover = $result.snapshot.cutover.mem0.status
} | ConvertTo-Json -Depth 4
exit 0
