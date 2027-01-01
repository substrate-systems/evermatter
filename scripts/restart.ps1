# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the D5 removal review flips it.
# Restart the Evermatter service properly: wait for STOP_PENDING to finish
# before starting. No UAC needed (sdset granted RPWPCR to your user).
#
# Usage:
#   pwsh -File scripts/restart.ps1
#   pwsh -File scripts/restart.ps1 -Force   # also kills orphan python.exe procs
#   pwsh -File scripts/restart.ps1 -Profile lean    # lexical-only service

param(
    [switch]$Force,
    [string]$ServiceName = "",
    [ValidateSet("lean", "hybrid", "standard", "media")]
    [string]$Profile = "hybrid"
)

$ErrorActionPreference = "Stop"

. "$PSScriptRoot\_service-common.ps1"

function Wait-ServiceState {
    param([string]$Name, [string]$Target, [int]$TimeoutSec = 30)
    $start = Get-Date
    while ($true) {
        $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
        if ($svc -and $svc.Status -eq $Target) { return $true }
        if ((New-TimeSpan -Start $start -End (Get-Date)).TotalSeconds -ge $TimeoutSec) {
            throw "Timed out waiting for $Name to reach $Target (currently: $($svc.Status))"
        }
        Start-Sleep -Milliseconds 400
    }
}

$RepoRoot = Split-Path -Parent $PSScriptRoot

# --- Resolve the service and the venv it ACTUALLY runs -------------------------
# Back-compat with the kb-mcp -> exomem rename: boxes provisioned before that
# rename still run the service under the oldest name. Resolution tries the
# install names in order before doing anything else (the venv lookup below is
# keyed on the resolved name). See docs/deployment.md "Renaming an existing kb-mcp service".
$resolved = Resolve-EvermatterServiceName -ServiceName $ServiceName
if (-not $resolved) {
    $lookedFor = if ($ServiceName) { $ServiceName } else { $script:EvermatterServiceNames -join ", " }
    throw "No Evermatter service is registered (looked for: $lookedFor). Install one with scripts/install-service.ps1."
}
if ($ServiceName -and $resolved -ne $ServiceName) {
    Write-Warning "Service '$ServiceName' not found; falling back to '$resolved'."
}
$ServiceName = $resolved

# A -Release install points NSSM at a sibling PyPI-backed venv, not $RepoRoot\.venv.
# This script used to hardcode the repo venv, so on a release box the doctor gate
# below inspected an environment the service never loads -- passing or failing for
# reasons unrelated to the thing being restarted. Ask NSSM instead.
$ServicePy = Get-EvermatterServicePython -ServiceName $ServiceName
if ($ServicePy) {
    $VenvPy = $ServicePy
    Write-Host "Service venv: $VenvPy"
} else {
    $VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    Write-Warning "Could not read the service interpreter from the registry; falling back to the repo venv ($VenvPy). The preflight may not reflect what the service runs."
}
$PyvenvCfg = Join-Path (Split-Path -Parent (Split-Path -Parent $VenvPy)) "pyvenv.cfg"

# --- Self-heal the interpreter ------------------------------------------------
# Kaspersky periodically quarantines the uv-managed python.exe as a false
# positive. That leaves the venv (and this service) with no interpreter, so the
# app can't start and NSSM parks the service in PAUSED - which surfaces as a 502
# at the Tailscale funnel. If the venv interpreter won't run, reinstall it
# before (re)starting. Add a Kaspersky exclusion for %APPDATA%\uv\python to stop
# the quarantine at the source; this just makes recovery automatic.

function Get-DotenvValue {
    param([string]$Name)
    return Get-EvermatterDotenvValue -RepoRoot $RepoRoot -Name $Name
}

function Invoke-DoctorGate {
    param([string]$Profile)
    $args = @("-m", "exomem", "doctor", "--profile", $Profile)
    $vault = Get-DotenvValue "EVERMATTER_VAULT_PATH"
    if ($vault) { $args += @("--vault", $vault) }
    Write-Host "Preflight: evermatter doctor --profile $Profile..."
    # The doctor reads the .env of the service's own folder when this script starts there, also for a second service. The
    # setting goes back afterwards: a script that runs in an open session shares that session's environment.
    $folderBefore = $env:EVERMATTER_FOLDER_ENV
    $env:EVERMATTER_FOLDER_ENV = $RepoRoot
    try {
        & $VenvPy @args
    } finally {
        $env:EVERMATTER_FOLDER_ENV = $folderBefore
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Doctor preflight failed for profile '$Profile'. Install the missing extras (for example: uv sync --frozen --extra embeddings) before restarting."
    }
}

function Test-VenvInterpreter {
    if (-not (Test-Path $VenvPy)) { return $false }
    try { & $VenvPy --version 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) }
    catch { return $false }
}

if (-not (Test-VenvInterpreter)) {
    Write-Warning "venv interpreter not runnable (Kaspersky quarantine?) - reinstalling..."
    $pyVer = $null
    if (Test-Path $PyvenvCfg) {
        $hit = Select-String -Path $PyvenvCfg -Pattern 'version_info\s*=\s*([0-9]+\.[0-9]+\.[0-9]+)'
        if ($hit) { $pyVer = $hit.Matches[0].Groups[1].Value }
    }
    # `uv python install` is a no-op if a partial dir exists, so force --reinstall.
    if ($pyVer) { uv python install $pyVer --reinstall } else { uv python install --reinstall }
    if (-not (Test-VenvInterpreter)) {
        throw "Interpreter still not runnable after reinstall. Check Kaspersky Quarantine and add an exclusion for $env:APPDATA\uv\python, then retry."
    }
    Write-Host "  interpreter restored."
}

Invoke-DoctorGate -Profile $Profile

# Captured before the stop so the verification below can prove the interpreter
# actually reloaded. A version comparison cannot: /health reports distribution
# metadata read from disk, so it serves a new version the moment the wheel
# changes, restart or no restart.
$workerBefore = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
if ($workerBefore) { Write-Host "Worker process before restart: pid $workerBefore" }

Write-Host "Stopping $ServiceName..."
sc.exe stop $ServiceName | Out-Null
Wait-ServiceState -Name $ServiceName -Target 'Stopped'
Write-Host "  stopped."

if ($Force) {
    $orphans = Get-Process python -ErrorAction SilentlyContinue
    if ($orphans) {
        Write-Host "Killing $($orphans.Count) orphan python process(es)..."
        $orphans | Stop-Process -Force -ErrorAction SilentlyContinue
    }
}

# Archive the app log (instead of deleting it) so the post-restart tail shows
# only this session while the previous session's diagnostics are still
# recoverable from logs\archive\. Also prune NSSM's uncapped service.out/err
# rotation pile.
$logDir = Get-EvermatterLogDir -PythonPath $VenvPy
if (-not $logDir) {
    $logDir = Join-Path (Split-Path -Parent $PSScriptRoot) "logs"
    Write-Warning "Could not resolve the app log directory from the service interpreter; falling back to $logDir. Archiving and the tail below may target a directory nothing writes to."
}
# The app log under either product name; a folder that holds the old name keeps it.
$logPaths = @("exomem.log", "evermatter.log") | ForEach-Object { Join-Path $logDir $_ }
foreach ($path in $logPaths) {
    Backup-EvermatterAppLog -LogPath $path -ArchiveDir (Join-Path $logDir "archive") -Keep 10
}
Limit-EvermatterServiceLogPile -LogDir $logDir -Keep 20

Write-Host "Starting $ServiceName..."
sc.exe start $ServiceName | Out-Null
Wait-ServiceState -Name $ServiceName -Target 'Running'
Write-Host "  running."

# `Running` is NSSM's state, not the worker's: the Python child is spawned just
# after, so poll for it rather than reading once and concluding it is absent.
$workerAfter = 0
foreach ($attempt in 1..25) {
    Start-Sleep -Milliseconds 400
    $workerAfter = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
    if ($workerAfter -and $workerAfter -ne $workerBefore) { break }
}
Assert-EvermatterServiceRestarted -Before $workerBefore -After $workerAfter -ServiceName $ServiceName

# Give the app a beat to write its startup banner.
Start-Sleep -Seconds 2

# Whichever name the started release writes; both were archived above.
$logPath = $logPaths | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($logPath) {
    Write-Host ""
    Write-Host "Log tail:"
    Get-Content $logPath -Tail 8
} else {
    Write-Warning "No app log in $logDir yet - service may still be initializing."
}
