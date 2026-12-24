# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the service parameters it writes are a unit; the D5 removal review flips it.
# Install Evermatter as a Windows service via NSSM.
#
# Prereqs:
#   - NSSM installed (https://nssm.cc/download) and on PATH, OR pass -NssmPath.
#   - uv installed and on PATH.
#   - For repo-mode installs, `uv sync` has been run in repo root so .venv exists.
#     For release installs, pass -Release and the script creates/updates a sibling
#     PyPI-backed service venv.
#   - .env exists in the repo root with the GitHub OAuth vars set
#     (EVERMATTER_BASE_URL, EVERMATTER_GITHUB_USERNAME, GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET).
#
# Usage:
#   pwsh -File scripts/install-service.ps1 -Release
#   pwsh -File scripts/install-service.ps1 -NssmPath "C:\path\to\nssm.exe"
#   pwsh -File scripts/install-service.ps1 -Release -Profile lean    # lexical-only service
#   pwsh -File scripts/install-service.ps1 -Release -Profile media
#
# Uninstall:
#   nssm stop <service-name>
#   nssm remove <service-name> confirm

param(
    [string]$NssmPath = "nssm",
    [string]$ServiceName = "",
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8765,
    [ValidateSet("lean", "hybrid", "standard", "media")]
    [string]$Profile = "standard",
    [switch]$Release,
    [string]$ServiceRoot = "",
    [string]$PackageVersion = "",
    [ValidateSet("auto", "always", "never")]
    [string]$CudaTorch = "auto",
    [switch]$ResumeStoppedTransition,
    [switch]$MoveToNewNames,
    [switch]$UndoMoveToNewNames
)

$ErrorActionPreference = "Stop"

. "$PSScriptRoot\_service-common.ps1"
if ($MoveToNewNames -and $UndoMoveToNewNames) { throw "-MoveToNewNames and -UndoMoveToNewNames are mutually exclusive." }
$moveRequested = $MoveToNewNames -or $UndoMoveToNewNames
if ($moveRequested -and @($PSBoundParameters.Keys | Where-Object { $_ -notin @("NssmPath", "MoveToNewNames", "UndoMoveToNewNames") }).Count -gt 0) {
    throw "The install-name move switches cannot be combined with install options."
}
if (-not $ServiceName) { $ServiceName = Get-EvermatterInstallServiceName }

# Service install/config needs a full admin token. With UAC enabled, a normal admin
# shell gets a *filtered* token and the nssm/sc calls fail ("Administrator access is
# needed" / "Access is denied") -- while the script's later Write-Host lines still
# print, making a failed run look like it succeeded. Self-elevate so behaviour is
# identical whether UAC is on (filtered token) or off (full token).
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "Not elevated - relaunching as administrator (approve the UAC prompt)..."
    $hostExe = (Get-Process -Id $PID).Path
    if (-not $hostExe) { $hostExe = "pwsh" }
    $relaunchArgs = @(
        "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", "`"$PSCommandPath`"",
        "-NssmPath", "`"$NssmPath`"",
        "-ServiceName", $ServiceName,
        "-BindHost", $BindHost,
        "-Port", $Port,
        "-Profile", $Profile,
        "-CudaTorch", $CudaTorch
    )
    if ($Release) { $relaunchArgs += "-Release" }
    if ($ServiceRoot) { $relaunchArgs += @("-ServiceRoot", "`"$ServiceRoot`"") }
    if ($PackageVersion) { $relaunchArgs += @("-PackageVersion", "`"$PackageVersion`"") }
    if ($ResumeStoppedTransition) { $relaunchArgs += "-ResumeStoppedTransition" }
    if ($moveRequested) {
        $moveSwitch = if ($UndoMoveToNewNames) { "-UndoMoveToNewNames" } else { "-MoveToNewNames" }
        $relaunchArgs = @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-NssmPath", "`"$NssmPath`"", $moveSwitch)
    }
    Start-Process -FilePath $hostExe -Verb RunAs -ArgumentList $relaunchArgs
    exit
}

if ($moveRequested) {
    $moveResult = Invoke-EvermatterInstallNameMove -NssmPath $NssmPath -Undo:$UndoMoveToNewNames
    exit $moveResult
}

$script:StateRootTransitionBegan = $false
$workerBefore = 0
$workerAfter = 0
$transitionReceipt = $null
$transitionIdentity = $null
$existingTransition = $false

function Wait-ServiceState {
    param([string]$Name, [string]$Target, [int]$TimeoutSec = 60)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
        if ($service -and $service.Status -eq $Target) { return }
        Start-Sleep -Milliseconds 400
    }
    throw "Timed out waiting for $Name to reach $Target."
}

function Stop-FailedStateRootTransition {
    if (-not $script:StateRootTransitionBegan) { return }
    $observedWorker = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
    if ($observedWorker -and $observedWorker -ne $workerBefore) { $workerAfter = $observedWorker }
    if ($existingTransition -and $transitionIdentity) {
        try {
            Publish-EvermatterFailedTransitionReceipt `
                @transitionIdentity `
                -ObservedWorkerPid $workerAfter | Out-Null
        } catch {
            Write-Host "Could not update the retained transition receipt: $($_.Exception.Message)" -ForegroundColor Red
        }
    }
    & $NssmPath stop $ServiceName | Out-Null
    try {
        if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
            Wait-ServiceState -Name $ServiceName -Target 'Stopped' -TimeoutSec 30
        }
        if ($existingTransition) {
            $transitionReceipt = Read-EvermatterTransitionReceipt @transitionIdentity
            Assert-EvermatterStoppedResumeAuthority -ServiceName $ServiceName -Receipt $transitionReceipt
        } else {
            if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
                Assert-EvermatterServiceStopped -ServiceName $ServiceName -CapturedPids @($workerAfter) -Ports @($Port)
            } else {
                Assert-EvermatterConfiguredPortUnbound -ServiceName $ServiceName -Port $Port
            }
        }
        Write-Host "State-root transition failed; service remains stopped." -ForegroundColor Yellow
    } catch {
        Write-Host "Could not prove the failed transition stopped the service: $($_.Exception.Message)" -ForegroundColor Red
    }
}

trap {
    Stop-FailedStateRootTransition
    Write-Host "SERVICE INSTALL FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

$repoRoot = (Resolve-Path "$PSScriptRoot\..").Path
$logDir = Join-Path $repoRoot "logs"

if (-not (Test-Path (Join-Path $repoRoot ".env"))) {
    throw ".env file missing in $repoRoot. See the Install section of README.md for the required GitHub OAuth vars."
}
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }

function Get-DotenvValue {
    param([string]$Name)
    return Get-EvermatterDotenvValue -RepoRoot $repoRoot -Name $Name
}

function Read-DotenvMap {
    $envPath = Join-Path $repoRoot ".env"
    $map = [ordered]@{}
    foreach ($line in Get-Content $envPath) {
        if ($line -match '^\s*([^#][A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$') {
            $name = $Matches[1].Trim()
            $value = $Matches[2].Trim()
            if (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            $map[$name] = $value
        }
    }
    return $map
}

function Set-NssmEnvironment {
    param([System.Collections.IDictionary]$Map)
    # Merge by name so an in-place upgrade preserves opaque entries that are
    # not represented in this checkout's dotenv. Never render the values.
    $merged = [ordered]@{}
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    try {
        $parameters = Get-ItemProperty -Path $key -ErrorAction Stop
        if ($parameters.PSObject.Properties.Name -contains "AppEnvironmentExtra") {
            foreach ($entry in @($parameters.AppEnvironmentExtra)) {
                $text = [string]$entry
                $separator = $text.IndexOf('=')
                if ($separator -gt 0) {
                    $merged[$text.Substring(0, $separator)] = $text.Substring($separator + 1)
                }
            }
        }
    } catch {
        $merged = [ordered]@{}
    }
    foreach ($entry in $Map.GetEnumerator()) {
        # A setting is one entry whatever its name: an entry that an earlier install stored under
        # another spelling is replaced, or the service would hold two names for one setting.
        $prefix = $script:EvermatterSettingPrefixes | Where-Object { ([string]$entry.Key).StartsWith($_, [System.StringComparison]::Ordinal) } | Select-Object -First 1
        if ($prefix) {
            $suffix = ([string]$entry.Key).Substring($prefix.Length)
            foreach ($other in $script:EvermatterSettingPrefixes) { $merged.Remove("$other$suffix") }
        }
        $merged[$entry.Key] = [string]$entry.Value
    }
    $args = @("set", $ServiceName, "AppEnvironmentExtra")
    foreach ($entry in $merged.GetEnumerator()) {
        $args += "$($entry.Key)=$($entry.Value)"
    }
    & $NssmPath @args | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to update the service environment (nssm exit $LASTEXITCODE)."
    }
}

function Test-McpEndpoint {
    param(
        [string]$HostName,
        [int]$EndpointPort,
        [int]$TimeoutSec = 60
    )
    $verifyHost = if ($HostName -in @("0.0.0.0", "::", "[::]")) { "127.0.0.1" } else { $HostName }
    $url = "http://${verifyHost}:${EndpointPort}/mcp"
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $lastStatus = 0
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $url -Method Get -SkipHttpErrorCheck -TimeoutSec 2
            $lastStatus = [int]$response.StatusCode
        } catch {
            $lastStatus = 0
        }
        if ($lastStatus -eq 401) {
            Write-Host "Verified $url -> 401 (healthy, OAuth enforced)."
            return
        }
        if ($lastStatus -eq 200) {
            throw "$url returned 200; OAuth is not enforced."
        }
        Start-Sleep -Seconds 1
    }
    throw "$url did not return the expected OAuth 401 (last status: $lastStatus)."
}

function Initialize-ReleaseVenv {
    # Everything here can download, so it runs while the old service still serves.
    #
    # Prefer the venv this box is ALREADY installed against. Re-running the
    # installer to upgrade must land in the same place, and the directory name is
    # whatever the original -ServiceRoot said -- 'exomem-service-ha' on this box,
    # not the 'exomem-service-release' default. Guessing wrong silently provisions
    # a second venv and leaves the service running the old one.
    $existingRoot = Get-EvermatterServiceRoot -PythonPath (Get-EvermatterServicePython -ServiceName $ServiceName)
    $root = if ($ServiceRoot) {
        $ServiceRoot
    } elseif ($existingRoot) {
        Write-Host "Reusing the venv '$ServiceName' is already installed against: $existingRoot"
        $existingRoot
    } else {
        Join-Path (Split-Path -Parent $repoRoot) "exomem-service-release"
    }
    if (-not (Test-Path $root)) { New-Item -ItemType Directory -Path $root | Out-Null }
    $venvPython = Join-Path $root ".venv\Scripts\python.exe"
    $fetched = $false
    if (Test-Path $venvPython) {
        $fetched = Save-EvermatterServicePython -Python $venvPython
    } else {
        Write-Host "Creating release service venv at $root\.venv..."
        New-EvermatterServiceVenv -Path (Join-Path $root ".venv")
    }
    return @{ Python = $venvPython; PythonFetched = $fetched }
}

function Install-ReleaseVenv {
    param([hashtable]$Venv)

    $venvPython = $Venv.Python
    if ($Venv.PythonFetched) { Move-EvermatterServiceVenv -Python $venvPython }
    Install-EvermatterPackage -Python $venvPython -Profile $Profile -PackageVersion $PackageVersion
    Repair-TorchCuda -Python $venvPython -Profile $Profile -CudaTorch $CudaTorch
    return $venvPython
}

# --- STATE-ROOT MAIN TRANSITION: stop/prove/install/migrate/doctor/start -------
# An in-place install is an offline state transition. Capture the exact legacy
# worker before stopping; SCM state alone cannot reveal an orphan after NSSM's
# parent pid has disappeared.
$existingService = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
$vault = Get-DotenvValue "EVERMATTER_VAULT_PATH"
if (-not $vault) {
    throw "EVERMATTER_VAULT_PATH is required in .env for explicit offline state migration."
}
$bindingPath = Join-Path $repoRoot ".env"
$pinnedStateRoot = Resolve-EvermatterDotenvStateRootBinding -AppDirectory $repoRoot
Assert-EvermatterHostedStateRootUnambiguous -AppDirectory $repoRoot
if ($existingService) {
    $existingAppDirectory = Get-EvermatterServiceAppDirectory -ServiceName $ServiceName
    if (-not $existingAppDirectory -or [System.IO.Path]::GetFullPath($existingAppDirectory) -ne [System.IO.Path]::GetFullPath($repoRoot)) {
        throw "Existing service '$ServiceName' uses a different AppDirectory; its sticky state binding cannot be re-authored by this installer."
    }
}
# This creates folders and downloads, so it comes after every check of what is there, and while the old service serves.
if ($Release) { $releaseVenv = Initialize-ReleaseVenv }
if ($existingService) {
    $receiptPython = Get-EvermatterServicePython -ServiceName $ServiceName
    if (-not $receiptPython) {
        throw "Could not resolve the existing service interpreter for its durable transition receipt."
    }
    $oldEndpoint = Get-EvermatterServiceEndpoint -ServiceName $ServiceName
    $transitionIdentity = @{
        PythonPath = $receiptPython
        ServiceName = $ServiceName
        BindingPath = $bindingPath
        StateRoot = $pinnedStateRoot
        VaultPath = $vault
        TargetPort = $Port
    }
    $existingTransition = $true
    if ($existingService.Status -eq 'Running') {
        $workerBefore = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
        if (-not $workerBefore) {
            throw "Could not capture the running service worker pid; refusing an unprovable offline migration window."
        }
        $listenerPidsBefore = @(Get-EvermatterConfiguredListenerPids -ServiceName $ServiceName)
        $transitionReceipt = New-EvermatterTransitionReceipt @transitionIdentity `
            -Port ([int]$oldEndpoint.Port) `
            -WorkerPid $workerBefore `
            -ListenerPids $listenerPidsBefore
        $script:StateRootTransitionBegan = $true
        Write-Host "Stopping '$ServiceName' before replacing its interpreter..."
        & $NssmPath stop $ServiceName | Out-Null
        Wait-ServiceState -Name $ServiceName -Target 'Stopped'
        Assert-EvermatterServiceStopped `
            -ServiceName $ServiceName `
            -CapturedPids $transitionReceipt.proof_pids `
            -Ports @($transitionReceipt.port, $transitionReceipt.target_port)
    } elseif ($ResumeStoppedTransition -and $existingService.Status -eq 'Stopped') {
        $transitionReceipt = Read-EvermatterTransitionReceipt @transitionIdentity
        Assert-EvermatterStoppedResumeAuthority -ServiceName $ServiceName -Receipt $transitionReceipt
        $workerBefore = [int]$transitionReceipt.worker_pid
        $script:StateRootTransitionBegan = $true
    } else {
        throw "Existing service '$ServiceName' must be running for first entry; use -ResumeStoppedTransition only to continue a previously failed, proven-stopped transition."
    }
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "stopped"
} else {
    Assert-EvermatterConfiguredPortUnbound -ServiceName $ServiceName -Port $Port
    $script:StateRootTransitionBegan = $true
}

$receiptStateRoot = if ($transitionReceipt) { [string]$transitionReceipt.state_root } else { $pinnedStateRoot }
$pinnedStateRoot = Ensure-EvermatterDotenvStateRootBinding `
    -AppDirectory $repoRoot `
    -ExpectedStateRoot $receiptStateRoot
Set-EvermatterProcessSetting -Name "EVERMATTER_STATE_ROOT" -Value $pinnedStateRoot
if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "bound"
}

if ($Release) {
    $python = Install-ReleaseVenv -Venv $releaseVenv
    # Wheel-backed service venv: `resolve_log_dir()` resolves an unset
    # EVERMATTER_LOG_DIR to the decided machine-wide logs folder there (not a checkout).
    # `Get-EvermatterMachineDir` owns the same machine-wide decision and fallback root as the Python readers.
    $pinnedLogDir = Join-Path (Get-EvermatterMachineDir) "logs"
} else {
    $python = Join-Path $repoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $python)) {
        throw "Python venv not found at $python. Run 'uv sync' in $repoRoot first, or pass -Release to install a PyPI-backed service venv."
    }
    # Editable checkout: `resolve_log_dir()` resolves an unset EVERMATTER_LOG_DIR
    # to <repo>\logs there -- the same $logDir this script already uses for
    # the NSSM stdout/stderr redirects, and the same folder `restart.ps1`
    # tails.
    $pinnedLogDir = $logDir
}

$installedVersion = Get-EvermatterInstalledVersion -PythonPath $python
if (-not $installedVersion) {
    throw "The target interpreter has no installed evermatter or exomem distribution after installation."
}
if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "installed"
}

# Pin EVERMATTER_LOG_DIR explicitly rather than let the running service
# independently re-derive its own fallback. `$pinnedLogDir` is computed per
# install mode above to be the SAME value `resolve_log_dir()` (issue #552)
# already resolves an unset EVERMATTER_LOG_DIR to for the interpreter this
# install will actually run -- the decided machine-wide logs folder for the
# wheel-backed -Release venv, <repo>\logs for a repo-mode editable checkout. What it buys is that the service
# (via AppEnvironmentExtra below) and any operator-run CLI on this box
# (`evermatter doctor`, `evermatter trace`) PROVABLY agree, rather than merely
# happening to because both sides independently compute the identical
# formula. It also survives a future change to that fallback without silently
# moving where a running service's logs land underneath an operator who never
# re-ran this script. Respects an operator's own explicit `.env` override --
# only pins when unset there.
$serviceEnv = Read-DotenvMap
# The .env may name the log directory under any of its names; pin only when it names none.
if ($null -eq (Get-EvermatterMapSetting -Map $serviceEnv -Name "EVERMATTER_LOG_DIR" -Source ".env")) {
    $serviceEnv["EVERMATTER_LOG_DIR"] = $pinnedLogDir
}
$appLogDir = Get-EvermatterMapSetting -Map $serviceEnv -Name "EVERMATTER_LOG_DIR" -Source ".env"
Set-EvermatterProcessEnvFromMap -Map $serviceEnv -Source ".env"

$script:StateRootTransitionBegan = $true
Write-Host "Migrating machine-local state under the proven offline window..."
$migration = Invoke-EvermatterNative -CommandArgs @(
    $python, "-m", "exomem", "maintain", "--vault", $vault,
    "--migrate-state", "--offline", "--json"
)
if ($migration.ExitCode -ne 0) {
    throw "Offline state migration failed; '$ServiceName' remains stopped."
}
if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "migrated"
}

$doctorArgs = @("-m", "exomem", "doctor", "--profile", $Profile, "--vault", $vault)
Write-Host "Preflight: evermatter doctor --profile $Profile..."
& $python @doctorArgs
if ($LASTEXITCODE -ne 0) {
    throw "Doctor preflight failed for profile '$Profile'; '$ServiceName' remains stopped."
}

$remoteDoctorArgs = @("-m", "exomem", "doctor", "--profile", "remote", "--vault", $vault)
Write-Host "Preflight: evermatter doctor --profile remote..."
& $python @remoteDoctorArgs
if ($LASTEXITCODE -ne 0) {
    throw "Remote doctor preflight failed; '$ServiceName' remains stopped."
}

# Install, or reconfigure in place when already registered. `nssm install` against
# an existing service fails, which made re-running this script -- the documented
# way to upgrade -- unsafe, so nobody re-ran it and the service drifted 5 releases
# behind. Every `set` below is idempotent, so the two paths converge. Registration
# stays after both doctor gates so a fresh failed preflight leaves no auto-start
# service behind and the next ordinary invocation remains a fresh install.
if ($existingService) {
    Write-Host "Service '$ServiceName' is already registered; reconfiguring in place."
    & $NssmPath set $ServiceName Application $python
    & $NssmPath set $ServiceName AppParameters "-m exomem --transport streamable-http --host $BindHost --port $Port"
} else {
    & $NssmPath install $ServiceName $python "-m" "exomem" "--transport" "streamable-http" "--host" $BindHost "--port" $Port
}
& $NssmPath set $ServiceName AppDirectory $repoRoot
& $NssmPath set $ServiceName AppStdout (Join-Path $logDir "service.out.log")
& $NssmPath set $ServiceName AppStderr (Join-Path $logDir "service.err.log")
& $NssmPath set $ServiceName AppRotateFiles 1
& $NssmPath set $ServiceName AppRotateOnline 1
& $NssmPath set $ServiceName AppRotateBytes 10485760
& $NssmPath set $ServiceName Start SERVICE_AUTO_START
& $NssmPath set $ServiceName AppRestartDelay 5000
& $NssmPath set $ServiceName AppThrottle 10000
& $NssmPath set $ServiceName Description "Evermatter MCP server"
Set-NssmEnvironment -Map (ConvertTo-EvermatterPublishedSettings -Map $serviceEnv -Source ".env")

if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "doctor-passed"
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "starting"
}

& $NssmPath start $ServiceName
Wait-ServiceState -Name $ServiceName -Target 'Running'
$workerAfter = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "starting" -ObservedPids @($workerAfter)
}
if ($workerBefore) {
    Assert-EvermatterServiceRestarted -Before $workerBefore -After $workerAfter -ServiceName $ServiceName
} elseif (-not $workerAfter) {
    throw "The new service has no observable worker process after start."
}
Assert-EvermatterListenerOwnedByWorker -ServiceName $ServiceName -WorkerPid $workerAfter
$verifyHost = if ($BindHost -in @("0.0.0.0", "::", "[::]")) { "127.0.0.1" } else { $BindHost }
$healthUrl = "http://${verifyHost}:${Port}/health"
$health = Wait-EvermatterHealthVersion `
    -HealthUrl $healthUrl `
    -ExpectedVersion $installedVersion `
    -TimeoutSec 90
if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "started"
}

try {
    Test-McpEndpoint -HostName $BindHost -EndpointPort $Port
} catch {
    throw "Service endpoint verification failed: $_"
}
if ($existingTransition) {
    Set-EvermatterTransitionReceiptPhase @transitionIdentity -Phase "accepted"
    Remove-EvermatterTransitionReceipt @transitionIdentity
}
$script:StateRootTransitionBegan = $false

# Grant the invoking user start/stop rights on this service so future restarts
# don't require UAC. The ACL keeps SYSTEM/Admins/AuthenticatedUsers as-is and
# appends (A;;RPWPCR;;;<your-SID>) — RP=start, WP=stop, CR=user-defined control.
try {
    $sid = (New-Object System.Security.Principal.NTAccount("$env:USERDOMAIN\$env:USERNAME")).Translate([System.Security.Principal.SecurityIdentifier]).Value
    $currentAcl = (& sc.exe sdshow $ServiceName | Where-Object { $_ -match '^D:' } | Select-Object -First 1).Trim()
    if (-not $currentAcl) {
        Write-Warning "Could not read current service ACL via sc.exe sdshow; skipping no-UAC grant."
    } elseif ($currentAcl -match [Regex]::Escape($sid)) {
        Write-Host "User SID already in service ACL; skipping no-UAC grant."
    } else {
        $newAcl = $currentAcl + "(A;;RPWPCR;;;$sid)"
        # sc.exe reports failure via exit code + stderr text, not an exception —
        # piping to Out-Null used to swallow both and this script then claimed
        # success while the SD was unchanged (observed 2026-07-04). Check the
        # exit code AND verify the ACE actually landed before claiming it.
        $sdsetOut = & sc.exe sdset $ServiceName $newAcl 2>&1
        $sdsetExit = $LASTEXITCODE  # capture BEFORE sdshow below overwrites it
        $verifyAcl = (& sc.exe sdshow $ServiceName | Where-Object { $_ -match '^D:' } | Select-Object -First 1)
        if ($sdsetExit -ne 0) {
            Write-Warning "sc.exe sdset failed (exit ${sdsetExit}): $sdsetOut"
            Write-Warning "No-UAC grant NOT applied. Grant manually from an elevated shell: sc.exe sdset $ServiceName `"$newAcl`""
        } elseif ($verifyAcl -notmatch [Regex]::Escape($sid)) {
            Write-Warning "sc.exe sdset reported success but the ACE did not appear in sdshow; no-UAC grant NOT applied."
            Write-Warning "Grant manually from an elevated shell: sc.exe sdset $ServiceName `"$newAcl`""
        } else {
            Write-Host "Granted no-UAC start/stop rights on '$ServiceName' to $env:USERDOMAIN\$env:USERNAME."
            Write-Host "  Future restarts: sc.exe stop $ServiceName; sc.exe start $ServiceName  (no elevation needed)"
        }
    }
} catch {
    Write-Warning "Failed to grant no-UAC rights on '$ServiceName': $_"
    Write-Warning "Service is still installed and running; you can grant manually later."
}

$connectorPending = $false
$connectorContractPath = Join-Path $repoRoot "deploy\chatgpt\personal-plugin-contract.json"
if (Test-Path $connectorContractPath) {
    try {
        $connectorContract = Get-Content -Raw $connectorContractPath | ConvertFrom-Json
        $connectorPending = $connectorContract.refresh_required -eq $true
    } catch {
        Write-Warning "Could not read ChatGPT connector rollout contract: $_"
    }
}

if ($connectorPending) {
    Write-Warning "CHATGPT_PLUGIN_REFRESH_REQUIRED: service is running, but connector rollout is incomplete."
    Write-Host "  Confirm /health/ready.mcp_tool_surface_sha256 matches pending_tool_surface_sha256."
    Write-Host "  Refresh or recreate the ChatGPT Personal Plugin, then invoke read_instructions and search_memory from a fresh conversation."
    Write-Host "  Promote the pending digest to registered_tool_surface_sha256 only after that smoke test passes."
    Write-Host "Installed and started service '$ServiceName' bound to ${BindHost}:${Port}; connector promotion remains pending."
} else {
    Write-Host "Installed, started, and connector-cleared service '$ServiceName' bound to ${BindHost}:${Port}."
}
Write-Host "Logs: $logDir\service.out.log (stdout), service.err.log (stderr, NSSM-rotated); $appLogDir\exomem.log (app, EVERMATTER_LOG_DIR)"
