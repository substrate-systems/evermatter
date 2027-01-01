# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the D5 removal review flips it.
# Shared service-location helpers. Dot-source from the other scripts:
#   . "$PSScriptRoot\_service-common.ps1"
#
# Why this exists: the interpreter the service actually runs is NOT derivable from
# the repo layout. A release install points NSSM at a sibling PyPI-backed venv
# (scripts/install-service.ps1 -Release), whose directory name is whatever
# -ServiceRoot said at install time. Scripts that assumed "$repoRoot\.venv" have
# silently gated the wrong environment — restart.ps1 ran its doctor preflight
# against a venv the service never loads.
#
# The NSSM registry key is the single source of truth, so ask it.

# NOTE: deliberately no Set-StrictMode here. This file is dot-sourced, so any
# strictness set would leak into the caller's scope and change the behaviour of
# scripts that never opted in (restart.ps1 reads $svc.Status on a possibly-null
# service, which is fine unstrict and a hard error under StrictMode 3.0+).

# Service names to try, in order, when the caller doesn't pin one. 'kb-mcp' is the
# pre-rename name still registered on boxes provisioned before the exomem rename;
# see docs/deployment.md "Renaming an existing kb-mcp service".
$script:EvermatterServiceNames = @("evermatter", "exomem", "kb-mcp")


function Get-EvermatterLinkTargetPath {
    <# One link's target as a full path, with Windows junction device prefixes stripped. #>
    param(
        [Parameter(Mandatory)][System.IO.FileSystemInfo]$Item
    )

    $target = [string](@($Item.Target)[0])
    if (-not $target) { return $null }
    if ($target.StartsWith("\\?\UNC\")) { $target = "\\" + $target.Substring(8) }
    elseif ($target.StartsWith("\\?\")) { $target = $target.Substring(4) }
    if (-not [System.IO.Path]::IsPathRooted($target)) {
        $target = Join-Path $Item.Directory.FullName $target
    }
    return [System.IO.Path]::GetFullPath($target).TrimEnd('\', '/')
}

function Test-EvermatterLinkTo {
    param([string]$Link, [string]$Target)

    $item = Get-Item -LiteralPath $Link -Force -ErrorAction SilentlyContinue
    if (-not $item -or -not $item.LinkType) { return $false }
    $resolved = Get-EvermatterLinkTargetPath -Item $item
    return $null -ne $resolved -and
        $resolved -eq [System.IO.Path]::GetFullPath($Target).TrimEnd('\', '/')
}

function Test-EvermatterLinksThrough {
    <# Whether following Path's own links reaches Waypoint itself, not merely where it resolves. #>
    param([string]$Path, [string]$Waypoint)

    $waypointFull = [System.IO.Path]::GetFullPath($Waypoint).TrimEnd('\', '/')
    $current = $Path
    $seen = @{}
    while ($true) {
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if (-not $item -or -not $item.LinkType) { return $false }
        $key = [System.IO.Path]::GetFullPath($current).TrimEnd('\', '/')
        if ($seen.ContainsKey($key)) { return $false }
        $seen[$key] = $true
        $target = Get-EvermatterLinkTargetPath -Item $item
        if (-not $target) { return $false }
        if ($target -eq $waypointFull) { return $true }
        $current = $target
    }
}


function Get-EvermatterMachineDir {
    <# The machine-wide folder's own decision, anchored on %PROGRAMDATA% and never on one account's
       state home. A mirror of evermatter.install_names.windows_machine_dir, kept in step by
       tests/test_install_names.py. -Root exists so the mirror test can exercise any host layout. #>
    param([string]$Root = "")

    if (-not $Root) {
        $Root = if ($env:ProgramData) { $env:ProgramData } elseif ($env:ALLUSERSPROFILE) { $env:ALLUSERSPROFILE } else { "C:" + "\ProgramData" }
    }
    $new = Join-Path $Root "evermatter"
    $old = Join-Path $Root "exomem"
    $newItem = Get-Item -LiteralPath $new -Force -ErrorAction SilentlyContinue
    $oldItem = Get-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
    if (($newItem -and $newItem.PSIsContainer -and -not $newItem.LinkType) -or
        ((Test-EvermatterLinkTo -Link $old -Target $new) -and -not (Test-EvermatterLinksThrough -Path $new -Waypoint $old))) {
        return $new
    }
    if ($oldItem) { return $old }
    return $new
}

function Get-EvermatterInstallServiceName {
    <# The service name the installer uses: an installed evermatter service wins, then an installed
       exomem one, else a fresh install takes evermatter. Installs never adopt kb-mcp. #>
    $serviceCommand = Get-Command Get-Service -ErrorAction SilentlyContinue
    if ($serviceCommand -and (Get-Service -Name "evermatter" -ErrorAction SilentlyContinue)) { return "evermatter" }
    if ($serviceCommand -and (Get-Service -Name "exomem" -ErrorAction SilentlyContinue)) { return "exomem" }
    return "evermatter"
}

function Resolve-EvermatterServiceName {
    <#
    .SYNOPSIS
      Return the first installed service name, or $null when none is registered.
    #>
    param([string]$ServiceName = "")

    $candidates = if ($ServiceName) { @($ServiceName) } else { $script:EvermatterServiceNames }
    $serviceCommand = Get-Command Get-Service -ErrorAction SilentlyContinue
    if (-not $serviceCommand) { return $null }
    foreach ($name in $candidates) {
        if (Get-Service -Name $name -ErrorAction SilentlyContinue) { return $name }
    }
    return $null
}

function Get-EvermatterServicePython {
    <#
    .SYNOPSIS
      Return the interpreter path NSSM launches for $ServiceName, or $null.
    .DESCRIPTION
      Reads HKLM\SYSTEM\CurrentControlSet\Services\<name>\Parameters\Application.
      That value is REG_EXPAND_SZ, so it may carry unexpanded %VARS%. Reading it
      needs no elevation. Returns $null (never throws) when the service isn't
      installed, wasn't installed by NSSM, or the recorded path is gone — callers
      decide whether that's fatal.
    #>
    param([string]$ServiceName)

    if (-not $ServiceName) { return $null }
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    try {
        $params = Get-ItemProperty -Path $key -ErrorAction Stop
    } catch {
        return $null
    }
    if (-not ($params.PSObject.Properties.Name -contains "Application")) { return $null }

    $application = [Environment]::ExpandEnvironmentVariables([string]$params.Application)
    if (-not $application) { return $null }
    if (-not (Test-Path $application)) {
        Write-Warning "Service '$ServiceName' is registered against '$application', which does not exist."
        return $null
    }
    return $application
}

function Get-EvermatterServiceAppDirectory {
    <# Return NSSM's dotenv/application directory without reading its contents. #>
    param([string]$ServiceName)

    if (-not $ServiceName) { return $null }
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    try {
        $parameters = Get-ItemProperty -Path $key -ErrorAction Stop
    } catch {
        return $null
    }
    if (-not ($parameters.PSObject.Properties.Name -contains "AppDirectory")) {
        return $null
    }
    $directory = [Environment]::ExpandEnvironmentVariables([string]$parameters.AppDirectory)
    if (-not $directory -or -not (Test-Path -LiteralPath $directory -PathType Container)) {
        return $null
    }
    return $directory
}

function Resolve-EvermatterSetting {
    <#
    .SYNOPSIS
      Read EVERMATTER_X, else EXOMEM_X, else KB_MCP_X from one source.
    .DESCRIPTION
      The package (env_compat) holds this rule, and scripts/_service-common.sh keeps
      the same copy for the shell readers; tests/test_setting_names_in_step.py keeps them in
      step. A placement setting (it picks the vault or a state root) that the source
      names both EVERMATTER_X and EXOMEM_X with different values is refused, because a
      guess runs on the wrong data. The message names both variables, never the values.
      Any other conflict lets EVERMATTER_X win. -Lookup takes one literal name and returns
      its value, or $null when the source does not set it; an empty value counts as set.
    #>
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Source,
        [Parameter(Mandatory)][scriptblock]$Lookup
    )

    if (-not $Name.StartsWith("EVERMATTER_")) { return (& $Lookup $Name) }
    $suffix = $Name.Substring("EVERMATTER_".Length)
    $canonical = & $Lookup "EVERMATTER_$suffix"
    $previous = & $Lookup "EXOMEM_$suffix"
    $legacy = & $Lookup "KB_MCP_$suffix"
    if ($null -ne $canonical) {
        # The closed set of settings that choose where data lives, defined by the package itself.
        if (($null -ne $previous) -and ($previous -cne $canonical) -and
            (@("VAULT_PATH", "STATE_ROOT", "HOSTED_STATE_ROOT") -contains $suffix)) {
            throw "EXOMEM_$suffix and EVERMATTER_$suffix are set to different values in $Source, so it is unclear which to use. Set each value once, under its EVERMATTER_ name, and remove or unset the other name, then run it again."
        }
        return $canonical
    }
    if ($null -ne $previous) { return $previous }
    return $legacy
}

function Get-EvermatterDotenvLiteral {
    <# One literal name out of an exact dotenv file: its last value (as python-dotenv takes it), or $null when unset. #>
    param([string]$EnvPath, [string]$Name)

    if (-not (Test-Path -LiteralPath $EnvPath -PathType Leaf)) { return $null }
    $found = $null
    foreach ($line in Get-Content -LiteralPath $EnvPath) {
        if ($line -match "^\s*$([Regex]::Escape($Name))\s*=\s*(.*)\s*$") {
            $value = $Matches[1].Trim()
            if (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            $found = $value
        }
    }
    return $found
}

function Get-EvermatterMapSetting {
    <# Read EVERMATTER_X under any of its names out of a parsed dotenv map, or $null. #>
    param([System.Collections.IDictionary]$Map, [string]$Name, [string]$Source)

    $lookup = { param($literal) if ($Map.Contains($literal)) { [string]$Map[$literal] } else { $null } }.GetNewClosure()
    return Resolve-EvermatterSetting -Name $Name -Source $Source -Lookup $lookup
}

function Get-EvermatterProcessSetting {
    <# Read EVERMATTER_X under any of its names out of the process environment, or $null. #>
    param([string]$Name)

    $lookup = { param($literal) [Environment]::GetEnvironmentVariable($literal, "Process") }
    return Resolve-EvermatterSetting -Name $Name -Source "the process environment" -Lookup $lookup
}

# The prefixes a setting's name may carry: EVERMATTER_X is the name the package reads, the others are its
# aliases (the package's env_compat holds the rule).
$script:EvermatterSettingPrefixes = @("EVERMATTER_", "EXOMEM_", "KB_MCP_")

function Set-EvermatterProcessSetting {
    <#
    .SYNOPSIS
      Force EVERMATTER_X to a value for every process this script starts.
    .DESCRIPTION
      Sets EVERMATTER_X and removes the EXOMEM_X and KB_MCP_X spellings from the process
      environment. A child that inherited both names with different values refuses to start
      (the package rule), so a forced value that left an inherited alias in place would stop it.
    #>
    param(
        [Parameter(Mandatory)][string]$Name,
        [AllowEmptyString()][string]$Value
    )

    $own = $script:EvermatterSettingPrefixes[0]
    if (-not $Name.StartsWith($own, [System.StringComparison]::Ordinal) -or $Name.Length -eq $own.Length) {
        throw "Set-EvermatterProcessSetting takes an $own name, not $Name"
    }
    $suffix = $Name.Substring($own.Length)
    foreach ($prefix in $script:EvermatterSettingPrefixes | Select-Object -Skip 1) {
        # Remove-Item, not SetEnvironmentVariable($null): on Linux the latter leaves an empty
        # variable in a child's environment, which the package still counts as a second name.
        Remove-Item -LiteralPath "Env:$prefix$suffix" -ErrorAction SilentlyContinue
    }
    [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
}

function Set-EvermatterProcessEnvFromMap {
    <#
    .SYNOPSIS
      Load a parsed dotenv map into the process environment.
    .DESCRIPTION
      Each setting lands as EVERMATTER_X (EVERMATTER_, else EXOMEM_, else KB_MCP_; a placement
      conflict in the map throws) with its other spellings removed, so a value the map names
      replaces what the process inherited. Other names are set as they are.
    #>
    param([System.Collections.IDictionary]$Map, [string]$Source = "the dotenv")

    $loaded = @{}
    foreach ($key in @($Map.Keys)) {
        $prefix = $script:EvermatterSettingPrefixes | Where-Object { ([string]$key).StartsWith($_, [System.StringComparison]::Ordinal) } | Select-Object -First 1
        if (-not $prefix) {
            [Environment]::SetEnvironmentVariable([string]$key, [string]$Map[$key], "Process")
            continue
        }
        $canonical = "EVERMATTER_" + ([string]$key).Substring($prefix.Length)
        if ($loaded.ContainsKey($canonical)) { continue }
        $loaded[$canonical] = $true
        Set-EvermatterProcessSetting -Name $canonical -Value (Get-EvermatterMapSetting -Map $Map -Name $canonical -Source $Source)
    }
}

function ConvertTo-EvermatterPublishedSettings {
    <#
    .SYNOPSIS
      A parsed dotenv map with each setting once, under its published name EVERMATTER_X.
    .DESCRIPTION
      The value is the one the package reads (EVERMATTER_X, else EXOMEM_X, else KB_MCP_X; a
      placement conflict in the map throws), and the other spellings are dropped, so a unit
      built from the result never holds two names for one setting. Other names pass through.
    #>
    param([System.Collections.IDictionary]$Map, [string]$Source = "the dotenv")

    $published = [ordered]@{}
    foreach ($key in @($Map.Keys)) {
        $prefix = $script:EvermatterSettingPrefixes | Where-Object { ([string]$key).StartsWith($_, [System.StringComparison]::Ordinal) } | Select-Object -First 1
        if (-not $prefix) {
            $published[[string]$key] = $Map[$key]
            continue
        }
        $suffix = ([string]$key).Substring($prefix.Length)
        if ($published.Contains("EVERMATTER_$suffix")) { continue }
        $published["EVERMATTER_$suffix"] = Get-EvermatterMapSetting -Map $Map -Name "EVERMATTER_$suffix" -Source $Source
    }
    return $published
}

function Get-EvermatterStateHome {
    <# The state home under the machine's one product name: evermatter when that state home is a
       real directory or the exomem one links to it without the new one linking back; else exomem
       when it exists; else evermatter. A mirror of evermatter.machine_paths.name_for, kept in step
       by tests/test_state_move.py. #>
    $base = if ($env:LOCALAPPDATA) {
        $env:LOCALAPPDATA
    } else {
        Join-Path $env:USERPROFILE "AppData\Local"
    }
    $new = Join-Path $base "evermatter"
    $old = Join-Path $base "exomem"
    $newItem = Get-Item -LiteralPath $new -Force -ErrorAction SilentlyContinue
    $oldItem = Get-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
    if (($newItem -and $newItem.PSIsContainer -and -not $newItem.LinkType) -or
        ($newItem -and $newItem.PSIsContainer -and
            (Test-EvermatterLinkTo -Link $old -Target $new) -and
            -not (Test-EvermatterLinksThrough -Path $new -Waypoint $old))) {
        return $new
    }
    if ($oldItem) {
        return $old
    }
    return $new
}

function Get-EvermatterDefaultManagedStateRoot {
    <# Pin the installer/operator user's platform default for LocalSystem too. #>
    return Join-Path (Get-EvermatterStateHome) "state"
}

function Get-EvermatterDotenvStateRootBinding {
    <# Read and validate the existing managed binding without changing it. #>
    param([string]$AppDirectory)

    $envPath = Join-Path $AppDirectory ".env"
    if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
        throw "The managed service dotenv is missing; cannot bind EVERMATTER_STATE_ROOT."
    }
    # The binding may be named EVERMATTER_, EXOMEM_ or KB_MCP_STATE_ROOT; one name set twice
    # to different values is its own conflict.
    $lookup = {
        param($literal)
        $observed = @()
        foreach ($line in Get-Content -LiteralPath $envPath) {
            if ($line -match "^\s*$([Regex]::Escape($literal))\s*=\s*(.*)\s*$") {
                $value = $Matches[1].Trim()
                if (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))) {
                    $value = $value.Substring(1, $value.Length - 2)
                }
                $observed += $value
            }
        }
        if ($observed.Count -gt 1 -and @($observed | Select-Object -Unique).Count -ne 1) {
            throw "The managed dotenv contains conflicting $literal bindings."
        }
        if ($observed.Count) { [string]$observed[-1] } else { $null }
    }.GetNewClosure()
    $bound = Resolve-EvermatterSetting -Name "EVERMATTER_STATE_ROOT" -Source $envPath -Lookup $lookup
    if (-not $bound) { return "" }
    if (-not [System.IO.Path]::IsPathFullyQualified($bound)) {
        throw "The managed EVERMATTER_STATE_ROOT binding must be absolute."
    }
    return [System.IO.Path]::GetFullPath($bound)
}

function Resolve-EvermatterDotenvStateRootBinding {
    <# Select the sticky binding without writing it. #>
    param(
        [string]$AppDirectory,
        [string]$PreferredRoot = ""
    )

    $existing = Get-EvermatterDotenvStateRootBinding -AppDirectory $AppDirectory
    $selected = if ($existing) { $existing } elseif ($PreferredRoot) { $PreferredRoot } else { Get-EvermatterDefaultManagedStateRoot }
    if (-not [System.IO.Path]::IsPathFullyQualified($selected)) {
        throw "The managed EVERMATTER_STATE_ROOT binding must be absolute."
    }
    return [System.IO.Path]::GetFullPath($selected)
}

function Assert-EvermatterHostedStateRootUnambiguous {
    <#
    .SYNOPSIS
      Refuse an EVERMATTER_/EXOMEM_ conflict on the hosted state root, in the dotenv or the process.
    .DESCRIPTION
      Call it with the vault and state-root reads, before the service stops or anything is
      published: the first process that reads the hosted state root refuses a conflict, and by
      then the service is down. Throws the resolver's message, which names both variables and no value.
    #>
    param([string]$AppDirectory)

    $null = Get-EvermatterDotenvValue -RepoRoot $AppDirectory -Name "EVERMATTER_HOSTED_STATE_ROOT"
    $null = Get-EvermatterProcessSetting -Name "EVERMATTER_HOSTED_STATE_ROOT"
}

function Ensure-EvermatterDotenvStateRootBinding {
    <#
      Persist one no-secret-output state-root authority in the service dotenv.
      python-dotenv loads AppDirectory/.env with override=True before readiness,
      so this exact value is shared by LocalSystem and the operator-run target
      interpreter without writing the admin-only NSSM registry key.
    #>
    param(
        [string]$AppDirectory,
        [string]$ExpectedStateRoot = ""
    )

    $envPath = Join-Path $AppDirectory ".env"
    $existing = Get-EvermatterDotenvStateRootBinding -AppDirectory $AppDirectory
    $bound = Resolve-EvermatterDotenvStateRootBinding -AppDirectory $AppDirectory -PreferredRoot $ExpectedStateRoot
    if ($ExpectedStateRoot) {
        $expected = [System.IO.Path]::GetFullPath($ExpectedStateRoot)
        if ($bound -ne $expected) {
            throw "The managed EVERMATTER_STATE_ROOT binding does not match the durable transition receipt."
        }
    }
    if (-not $existing) {
        $raw = [System.IO.File]::ReadAllText($envPath)
        # A binding that this writes is persisted as EVERMATTER_STATE_ROOT. An empty binding under
        # any name is filled in that name's place and the dotenv's other names for it are removed,
        # so the dotenv never holds two names for the state root.
        $named = '(?m)^([ \t]*)(?:EVERMATTER_STATE_ROOT|EXOMEM_STATE_ROOT|KB_MCP_STATE_ROOT)[ \t]*=[^\r\n]*(\r?\n)?'
        if ($raw -match $named) {
            $script:EvermatterStateRootWritten = $false
            $filled = [regex]::Replace($raw, $named, {
                param($m)
                if ($script:EvermatterStateRootWritten) { return "" }
                $script:EvermatterStateRootWritten = $true
                "$($m.Groups[1].Value)EVERMATTER_STATE_ROOT=$bound$($m.Groups[2].Value)"
            })
            [System.IO.File]::WriteAllText($envPath, $filled, [System.Text.UTF8Encoding]::new($false))
        } else {
            $prefix = if ($raw.Length -eq 0 -or $raw.EndsWith("`n") -or $raw.EndsWith("`r")) { "" } else { "`r`n" }
            [System.IO.File]::AppendAllText(
                $envPath,
                "${prefix}EVERMATTER_STATE_ROOT=$bound`r`n",
                [System.Text.UTF8Encoding]::new($false)
            )
        }
    }
    return $bound
}

function Get-EvermatterServiceRoot {
    <#
    .SYNOPSIS
      Given <root>\.venv\Scripts\python.exe, return <root>. $null if it doesn't match.
    .DESCRIPTION
      Lets install/upgrade re-target the venv the service already uses instead of
      guessing a directory name. This is what keeps a box installed at
      'exomem-service-ha' from being silently re-provisioned into the
      'exomem-service-release' default.
    #>
    param([string]$PythonPath)

    if (-not $PythonPath) { return $null }
    $scripts = Split-Path -Parent $PythonPath           # ...\.venv\Scripts
    if (-not $scripts) { return $null }
    $venv = Split-Path -Parent $scripts                 # ...\.venv
    if (-not $venv) { return $null }
    if ((Split-Path -Leaf $venv) -ne ".venv") { return $null }
    return Split-Path -Parent $venv                     # ...\<root>
}

function Get-EvermatterInstalledVersion {
    <#
    .SYNOPSIS
      Return the exomem version installed in a given interpreter, or $null.
    #>
    param([string]$PythonPath)

    if (-not $PythonPath -or -not (Test-Path $PythonPath)) { return $null }
    # The release installs under `evermatter` or, for installs made before the
    # rename, `exomem`; read whichever name the interpreter has. A copy of
    # install_info.DISTRIBUTION_NAMES, temporary: openspec rename-to-evermatter task 4.2 retires it.
    $probe = "import importlib.metadata as m`nfor n in ('evermatter', 'exomem'):`n    try:`n        print(m.version(n))`n        break`n    except m.PackageNotFoundError:`n        continue`nelse:`n    raise SystemExit(1)"
    $out = & $PythonPath -c $probe 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $version = ($out | Select-Object -First 1)
    if (-not $version) { return $null }
    return $version.Trim()
}

function Get-EvermatterDotenvValue {
    <#
    .SYNOPSIS
      Read a single setting out of <repo>\.env under any of its names, or $null.
    #>
    param(
        [string]$RepoRoot,
        [string]$Name
    )

    $envPath = Join-Path $RepoRoot ".env"
    $lookup = { param($literal) Get-EvermatterDotenvLiteral -EnvPath $envPath -Name $literal }.GetNewClosure()
    return Resolve-EvermatterSetting -Name $Name -Source $envPath -Lookup $lookup
}

function Get-EvermatterServiceEndpoint {
    <#
    .SYNOPSIS
      Return @{ Host; Port } parsed from the service's registered AppParameters.
    .DESCRIPTION
      Reads the actual --host/--port the service was installed with rather than
      assuming the defaults, so health checks probe the right socket. Falls back to
      127.0.0.1:8765 (the install default) when the key can't be read. A wildcard
      bind is rewritten to loopback because you can't connect to 0.0.0.0.
    #>
    param([string]$ServiceName)

    $result = @{ Host = "127.0.0.1"; Port = 8765 }
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    try {
        $params = Get-ItemProperty -Path $key -ErrorAction Stop
    } catch {
        return $result
    }
    if (-not ($params.PSObject.Properties.Name -contains "AppParameters")) { return $result }

    $appParams = [string]$params.AppParameters
    if ($appParams -match '--host\s+(\S+)') {
        $parsed = $Matches[1]
        if ($parsed -in @("0.0.0.0", "::", "[::]")) { $parsed = "127.0.0.1" }
        $result.Host = $parsed
    }
    if ($appParams -match '--port\s+(\d+)') { $result.Port = [int]$Matches[1] }
    return $result
}

function Assert-EvermatterPowerShell7 {
    <#
    .SYNOPSIS
      Refuse to run under Windows PowerShell 5.1, which cannot execute these scripts.
    .DESCRIPTION
      Not a style preference: the deploy path calls
      `Invoke-WebRequest -SkipHttpErrorCheck`, which is PowerShell 7.0+ only. Under
      5.1 the run used to die partway with a NativeCommandError on an ordinary `uv`
      banner -- a message that named neither the shell nor the real requirement.
    #>
    param([string]$ScriptName)

    if ($PSVersionTable.PSVersion.Major -ge 7) { return }
    throw "$ScriptName requires PowerShell 7+ (pwsh); this is Windows PowerShell $($PSVersionTable.PSVersion). Re-run with: pwsh -File scripts/$ScriptName"
}

function Invoke-EvermatterNative {
    <#
    .SYNOPSIS
      Run a native command, return its exit code and captured output, and never let
      its stderr masquerade as a failure.
    .DESCRIPTION
      `uv` writes its ENTIRE plan to stderr by design -- the "Using Python 3.13.11
      environment at: ..." banner, "Resolved N packages", and the "+ exomem==X"
      lines all arrive there and nothing arrives on stdout. So the streams have to
      be merged with 2>&1 for the output to be logged at all.

      The hazard is what that merge does under `$ErrorActionPreference = "Stop"`,
      which every calling script sets: Windows PowerShell 5.1 raises a terminating
      NativeCommandError on the FIRST merged stderr record, even when the command
      exits 0. That turned an informational banner into an aborted deploy (#578).

      Both preference assignments below are function-scoped -- PowerShell shadows
      the caller's value for this frame only and restores it on return -- so the
      calling script keeps "Stop" semantics everywhere else. $ErrorActionPreference
      keeps a stderr line from being fatal; $PSNativeCommandUseErrorActionPreference
      (7.3+; a harmless unused variable on 5.1) keeps a NONZERO EXIT from throwing
      before the code can be returned, which is what leaves "uv failed" reportable
      as something other than "uv did nothing".
    #>
    param(
        [string[]]$CommandArgs,
        [switch]$Quiet
    )

    $ErrorActionPreference = "Continue"
    $PSNativeCommandUseErrorActionPreference = $false

    # Without this, a missing executable leaves $LASTEXITCODE at whatever the
    # previous command set -- readable as success.
    if (-not (Get-Command $CommandArgs[0] -ErrorAction SilentlyContinue)) {
        throw "Required command '$($CommandArgs[0])' was not found on PATH."
    }

    $merged = & $CommandArgs[0] @($CommandArgs[1..($CommandArgs.Count - 1)]) 2>&1
    $code = $LASTEXITCODE
    $lines = @(foreach ($item in $merged) {
        if ($item -is [System.Management.Automation.ErrorRecord]) { $item.ToString() } else { [string]$item }
    })
    if (-not $Quiet) { foreach ($line in $lines) { Write-Host $line } }
    return @{ ExitCode = $code; Lines = $lines }
}

function Invoke-LoggedNative {
    <#
    .SYNOPSIS
      Run a native command, echo its output, and return its exit code.
    #>
    param([string[]]$CommandArgs)

    return (Invoke-EvermatterNative -CommandArgs $CommandArgs).ExitCode
}

$script:EvermatterServicePythonTool = Join-Path (Split-Path -Parent $PSScriptRoot) "src/evermatter/service_python.py"
$script:EvermatterOldPythonWarning = "uv could not provide a Python with the SQLite that the Rust save core needs, so saves go through Python. Update uv with 'uv self update' or allow it to download Python; the next upgrade tries again."
$script:EvermatterServicePythonSeconds = 900

function Invoke-EvermatterServiceVenv {
    <#
    .SYNOPSIS
      Run `uv venv` with the Python that src/evermatter/service_python.py names, for the service environment at $Path, and return its exit code.
    .DESCRIPTION
      That Python lives beside the environment. In uv's shared directory, the download would move a link that other
      programs' environments start through, and change their Python too. A uv that goes over the time limit is stopped
      and reads as a failure.
    #>
    param([string]$Path, [string[]]$VenvArgs)

    $request = Select-String -Path $script:EvermatterServicePythonTool -Pattern '^REQUEST = "([^"]*)"$'
    $arguments = @("venv", "--managed-python", "--python", $request.Matches[0].Groups[1].Value) + $VenvArgs
    $start = [System.Diagnostics.ProcessStartInfo]::new((Get-Command uv -CommandType Application | Select-Object -First 1).Source)
    # Windows PowerShell 5.1 has neither ArgumentList nor a Kill that takes the children along.
    $start.Arguments = ($arguments | ForEach-Object { "`"$_`"" }) -join " "
    $start.UseShellExecute = $false
    $start.Environment["UV_PYTHON_INSTALL_DIR"] = "$Path-python"
    $uv = [System.Diagnostics.Process]::Start($start)
    if ($uv.WaitForExit(1000 * $script:EvermatterServicePythonSeconds)) { return $uv.ExitCode }
    if ($PSVersionTable.PSVersion.Major -ge 7) { $uv.Kill($true) } else { $uv.Kill() }
    $uv.WaitForExit()
    Write-Warning "uv took more than $script:EvermatterServicePythonSeconds seconds and was stopped."
    return 1
}

function New-EvermatterServiceVenv {
    param([string]$Path)

    if ((Invoke-EvermatterServiceVenv -Path $Path -VenvArgs @($Path)) -eq 0) { return }
    Write-Warning $script:EvermatterOldPythonWarning
    if ((Invoke-LoggedNative @("uv", "venv", $Path, "--python", "3.13")) -ne 0) { throw "uv venv failed" }
}

function Save-EvermatterServicePython {
    <#
    .SYNOPSIS
      Before an upgrade stops anything: fetch the service Python when the SQLite of $Python is too old. Returns
      whether Move-EvermatterServiceVenv can move the environment to it.
    .DESCRIPTION
      The release runs on the present Python too, so a failure here warns and the upgrade goes on.
    #>
    param([string]$Python)

    $judged = Invoke-EvermatterNative -CommandArgs @($Python, "-I", $script:EvermatterServicePythonTool) -Quiet
    if ($judged.ExitCode -eq 0) { return $false }
    $venv = Split-Path -Parent (Split-Path -Parent $Python)
    $config = Join-Path $venv "pyvenv.cfg"
    if (-not (Test-Path $config) -or -not (Select-String -Path $config -Pattern '^version(_info)? = 3\.13(\.|$)' -Quiet)) {
        Write-Warning "$venv is not a Python 3.13 environment, so a move would lose its packages. It keeps an old SQLite, and saves go through Python."
        return $false
    }
    Write-Host "Fetching a Python with a newer SQLite for the service..."
    $scratch = Join-Path ([System.IO.Path]::GetTempPath()) "evermatter-python-$([guid]::NewGuid())"
    try {
        if ((Invoke-EvermatterServiceVenv -Path $venv -VenvArgs @($scratch)) -eq 0) { return $true }
    } finally {
        Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue
    }
    Write-Warning $script:EvermatterOldPythonWarning
    return $false
}

function Move-EvermatterServiceVenv {
    <#
    .SYNOPSIS
      Move a stopped service's environment to the fetched Python and keep its packages. It downloads nothing.
    #>
    param([string]$Python)

    $venv = Split-Path -Parent (Split-Path -Parent $Python)
    if ((Invoke-EvermatterServiceVenv -Path $venv -VenvArgs @("--offline", "--allow-existing", $venv)) -ne 0) {
        Write-Warning $script:EvermatterOldPythonWarning
    }
}

function Get-EvermatterPackageSpec {
    <#
    .SYNOPSIS
      Map a doctor profile to the PyPI requirement string, with optional pin.
    #>
    param(
        [string]$Profile,
        [string]$PackageVersion = ""
    )

    $extras = switch ($Profile) {
        "hybrid"   { "[embeddings]" }
        "standard" { "[embeddings,media,link]" }
        "media"    { "[embeddings,media,vision,diarization,ocr-second-reader,link]" }
        default    { "" }                      # lean
    }
    $pin = if ($PackageVersion) { "==$PackageVersion" } else { "" }
    return "exomem$extras$pin"
}

function Get-EvermatterInstallPlanVersion {
    <#
    .SYNOPSIS
      Pull the exomem version out of a `uv pip install` plan, or $null.
    .DESCRIPTION
      uv prints its plan as " + exomem==0.52.3" / " - exomem==0.52.2" (extras are
      normalised away, so the name is bare). It prints NO "+ exomem" line when it
      would install nothing -- "Would make no changes" / "Audited N packages" --
      which the caller reads as "the resolved target is what is already there".
    #>
    param([string[]]$Lines)

    foreach ($line in $Lines) {
        if ($line -match '^\s*\+\s*exomem==(\S+)\s*$') { return $Matches[1] }
    }
    return $null
}

function Resolve-EvermatterTargetVersion {
    <#
    .SYNOPSIS
      Return the concrete version an install of $PackageSpec would land, or $null.
    .DESCRIPTION
      `--dry-run` resolves without writing, so the operator can be told which
      version the run is about to land BEFORE it lands, and the post-install
      assertion has something concrete to compare against even when no
      -PackageVersion was pinned.

      `--refresh-package exomem` is load-bearing, not belt-and-braces: uv serves the
      package index out of its HTTP cache, so an unpinned `--upgrade` can resolve to
      a release that is no longer the latest and exit 0 having done nothing. A
      deploy script must not inherit that, and a target read through a stale cache
      would agree with the stale install and vouch for it.
    #>
    param(
        [string]$Python,
        [string]$PackageSpec,
        [string]$Installed = ""
    )

    $result = Invoke-EvermatterNative -Quiet -CommandArgs @(
        "uv", "pip", "install", "--dry-run", "--upgrade",
        "--refresh-package", "exomem", "--python", $Python, $PackageSpec
    )
    if ($result.ExitCode -ne 0) {
        Write-Warning "Could not resolve the target version for $PackageSpec (uv --dry-run exited $($result.ExitCode)):"
        foreach ($line in $result.Lines) { Write-Host "  uv: $line" }
        return $null
    }
    $planned = Get-EvermatterInstallPlanVersion -Lines $result.Lines
    if ($planned) { return $planned }
    # uv planned no change to Evermatter, so the resolved target is the installed one.
    if ($Installed) { return $Installed }
    return $null
}

function Assert-EvermatterInstallApplied {
    <#
    .SYNOPSIS
      Fail when an install reported success without changing what is installed.
    .DESCRIPTION
      #578: `uv` exited 0 having installed nothing, the script printed
      "Installed version: 0.52.2 -> 0.52.2" as a REPORT, and the deploy continued.
      The service restarted cleanly on the old build and every later observation
      was attributed to a release that was never deployed. before/after were
      already known; this turns the report into a gate.
    #>
    param(
        [string]$PackageSpec,
        [string]$Before = "",
        [string]$After = "",
        [string]$Target = ""
    )

    $was = if ($Before) { $Before } else { "not installed" }
    if (-not $After) {
        throw "Install of '$PackageSpec' reported success but no Evermatter version is importable from that interpreter (was: $was). Nothing was deployed."
    }
    if (-not $Target) {
        Write-Warning "Target version unresolved, so this run can only assert that SOMETHING is installed ($After). Re-run with -PackageVersion <version> for a checked upgrade."
        return
    }
    if ($After -ne $Target) {
        throw "Install did not take: '$PackageSpec' resolved to $Target, but the interpreter still reports $After (was: $was). uv exited 0 without applying the change; re-run with -PackageVersion $Target, and check that uv is not resolving from a stale index cache."
    }
}

function Install-EvermatterPackage {
    <#
    .SYNOPSIS
      Install/upgrade exomem into an existing interpreter. Throws on failure, and
      on a "success" that left the interpreter on the version it started on.
    #>
    param(
        [string]$Python,
        [string]$Profile,
        [string]$PackageVersion = ""
    )

    $pkg = Get-EvermatterPackageSpec -Profile $Profile -PackageVersion $PackageVersion
    $before = Get-EvermatterInstalledVersion -PythonPath $Python
    $target = Resolve-EvermatterTargetVersion -Python $Python -PackageSpec $pkg -Installed $before
    # A pin stays assertable even when the resolve could not run at all.
    if (-not $target -and $PackageVersion) { $target = $PackageVersion }
    Write-Host "  target:    $(if ($target) { $target } else { 'unresolved' })"

    Write-Host "Installing $pkg into $Python..."
    $code = Invoke-LoggedNative @("uv", "pip", "install", "--upgrade", "--refresh-package", "exomem", "--python", $Python, $pkg, "--compile-bytecode")
    if ($code -ne 0) { throw "uv pip install failed for $pkg (uv exit $code)" }

    $after = Get-EvermatterInstalledVersion -PythonPath $Python
    Assert-EvermatterInstallApplied -PackageSpec $pkg -Before $before -After $after -Target $target
}

function Repair-TorchCuda {
    <#
    .SYNOPSIS
      Restore the CUDA torch build that a plain `uv pip install` silently replaces.
    .DESCRIPTION
      `uv pip` (unlike `uv sync`) does NOT consult [tool.uv.sources], so installing
      exomem resolves torch from PyPI -- a CPU wheel -- clobbering the CUDA build and
      silently moving embeddings/media onto the CPU. The same hazard is documented in
      the Dockerfile.

      Reinstalls the SAME version the resolver chose, from the CUDA index. It never
      substitutes a different version: an earlier hardcoded pin here went stale and
      began downgrading torch on every upgrade.
    #>
    param(
        [string]$Python,
        [string]$Profile,
        [ValidateSet("auto", "always", "never")]
        [string]$CudaTorch = "auto"
    )

    if ($Profile -eq "lean") { return }
    $shouldCuda = switch ($CudaTorch) {
        "always" { $true }
        "never"  { $false }
        default  { [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue) }
    }
    if (-not $shouldCuda) { return }

    $installed = & $Python -c "import torch; print(torch.__version__)" 2>$null
    if ($LASTEXITCODE -ne 0) { $installed = $null }
    $installed = if ($installed) { ($installed | Select-Object -First 1).Trim() } else { $null }

    if (-not $installed) {
        Write-Host "Torch is not installed in this venv; nothing to repair."
        return
    }
    if ($installed -match '\+cu') {
        Write-Host "CUDA Torch already present ($installed); leaving it alone."
        return
    }

    $target = "torch==$(($installed -split '\+')[0])+cu132"
    Write-Host "Replacing CPU Torch ($installed) with the CUDA 13.2 build ($target)..."
    $code = Invoke-LoggedNative @(
        "uv", "pip", "install", "--python", $Python,
        "--default-index", "https://download.pytorch.org/whl/cu132", $target
    )
    if ($code -ne 0) {
        throw "$target is not available on https://download.pytorch.org/whl/cu132. The service would run on CPU. Pin a torch version that has a cu132 build, or pass -CudaTorch never to accept CPU deliberately."
    }

    # Assert the swap took. A CPU wheel here is the exact silent GPU regression this
    # function exists to prevent, so fail loudly rather than reporting success.
    $verify = & $Python -c "import torch; print(torch.__version__, torch.cuda.is_available())" 2>$null
    Write-Host "  torch now: $verify"
    if ($verify -notmatch '\+cu') {
        throw "CUDA Torch install reported success but torch is still '$verify'."
    }
}

function Get-EvermatterRepoVersion {
    <#
    .SYNOPSIS
      Return the version declared in the repo's pyproject.toml, or $null.
    .DESCRIPTION
      Deliberately offline. Comparing the service against the repo (rather than
      PyPI) keeps every gate usable on a disconnected box and preserves doctor's
      offline-by-contract design.
    #>
    param([string]$RepoRoot)

    $pyproject = Join-Path $RepoRoot "pyproject.toml"
    if (-not (Test-Path $pyproject)) { return $null }
    foreach ($line in Get-Content $pyproject) {
        if ($line -match '^\s*version\s*=\s*"([^"]+)"') { return $Matches[1] }
    }
    return $null
}

function Get-EvermatterUvToolName {
    <#
    .SYNOPSIS
      Return the name of the uv tool that owns the CLI, or $null.
    .DESCRIPTION
      The tool is `evermatter` or, for an install made before the rename, `exomem`.
      A tool keeps upgrading under its own name: installing the other name beside
      it would collide on the shared `exomem` and `kb` executables.
    #>
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { return $null }
    $listing = & uv tool list 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    foreach ($name in @("evermatter", "exomem")) {
        if ($listing | Where-Object { $_ -match "^$name(?:\s|$)" } | Select-Object -First 1) { return $name }
    }
    return $null
}

function Sync-EvermatterUvCli {
    <# Align only the lean uv-tool command; the service keeps its selected extras. #>
    param(
        [ValidateSet("auto", "always", "never")]
        [string]$Mode,
        [string]$ServiceVersion
    )

    if ($Mode -eq "never") {
        Write-Host "CLI sync disabled (-CliSync never)."
        return $false
    }
    $tool = Get-EvermatterUvToolName
    if ($Mode -eq "auto" -and -not $tool) {
        Write-Host "No uv tool named evermatter or exomem is installed; auto mode will not install one."
        return $false
    }
    if (-not $tool) { $tool = "evermatter" }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv is required for CLI sync. Install uv or pass -CliSync never."
    }
    if (-not $ServiceVersion) {
        throw "Cannot sync the CLI without a verified live service version."
    }
    Write-Host "Aligning lean uv-tool CLI to $tool==$ServiceVersion..."
    $code = Invoke-LoggedNative @("uv", "tool", "install", "--force", "$tool==$ServiceVersion", "--compile-bytecode")
    if ($code -ne 0) { throw "uv tool CLI sync failed for $tool==$ServiceVersion" }
    return $true
}

function Get-EvermatterManagedManifestPath {
    if ($env:EVERMATTER_MANAGED_INSTALL_MANIFEST) {
        return $env:EVERMATTER_MANAGED_INSTALL_MANIFEST
    }
    $root = if ($env:LOCALAPPDATA) {
        Join-Path $env:LOCALAPPDATA "Exomem"
    } else {
        Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "Exomem"
    }
    $legacy = Join-Path $root "managed-install.json"
    if (Test-Path -LiteralPath $legacy) { return $legacy }
    # Release boundary: a later release writes the record in the state home, so it is found there;
    # with no record yet, this release still writes the old folder.
    $found = Join-Path (Get-EvermatterStateHome) "managed-install.json"
    if (Test-Path -LiteralPath $found) { return $found }
    return $legacy
}

function Write-EvermatterManagedManifest {
    param(
        [string]$ServiceVersion,
        [string]$ServiceProfile,
        [string]$ServiceTarget,
        [string]$VaultRoot = ""
    )

    $path = Get-EvermatterManagedManifestPath
    $parent = Split-Path -Parent $path
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    $payload = [ordered]@{
        schema_version = 1
        service_version = $ServiceVersion
        service_profile = $ServiceProfile
        service_target = $ServiceTarget
        cli_profile = "lean"
        cli_route = "direct"
    }
    # Local CLI commands read the service's vault from here when the shell does not name one.
    if ($VaultRoot) { $payload.vault_root = $VaultRoot }
    $temporary = "$path.$PID.tmp"
    $payload | ConvertTo-Json | Set-Content -Path $temporary -Encoding utf8
    Move-Item -LiteralPath $temporary -Destination $path -Force
    Write-Host "Managed install manifest: $path"
}

function Backup-EvermatterAppLog {
    <#
    .SYNOPSIS
      Archive an app log to logs/archive/ under its own name (keep newest N) instead of
      deleting it outright, so a restart doesn't erase the previous session's
      diagnostics before anyone reads them.
    #>
    param(
        [string]$LogPath,
        [string]$ArchiveDir,
        [int]$Keep = 10
    )

    if (-not (Test-Path $LogPath)) { return }
    if (-not (Test-Path $ArchiveDir)) {
        New-Item -ItemType Directory -Path $ArchiveDir -Force | Out-Null
    }
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $product = [IO.Path]::GetFileNameWithoutExtension($LogPath)
    $dest = Join-Path $ArchiveDir "$product-$stamp.log"
    Move-Item -LiteralPath $LogPath -Destination $dest -Force
    $archives = @(
        Get-ChildItem -Path $ArchiveDir -Filter "$product-*.log" -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending
    )
    if ($archives.Count -gt $Keep) {
        $archives | Select-Object -Skip $Keep | Remove-Item -Force -ErrorAction SilentlyContinue
    }
}

function Limit-EvermatterServiceLogPile {
    <#
    .SYNOPSIS
      Prune NSSM's online-rotated service.out.log.*/service.err.log.* pile,
      keeping the newest N of each stream. NSSM's AppRotateOnline renames the
      live file on every rotation and never caps how many accumulate.
    #>
    param(
        [string]$LogDir,
        [int]$Keep = 20
    )

    foreach ($pattern in @("service.out.log.*", "service.err.log.*")) {
        $files = @(
            Get-ChildItem -Path $LogDir -Filter $pattern -ErrorAction SilentlyContinue |
                Sort-Object LastWriteTime -Descending
        )
        if ($files.Count -gt $Keep) {
            $files | Select-Object -Skip $Keep | Remove-Item -Force -ErrorAction SilentlyContinue
        }
    }
}

function Assert-EvermatterVisibleCliVersions {
    param(
        [string]$ExpectedVersion,
        [bool]$RequireOne = $false
    )

    $tool = Get-EvermatterUvToolName
    if (-not $tool) { $tool = "evermatter" }
    $commands = @(
        Get-Command evermatter, exomem, kb -All -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty Source -Unique
    )
    if ($RequireOne -and $commands.Count -eq 0) {
        throw "CLI sync completed but none of evermatter, exomem or kb is visible on PATH. Run 'uv tool update-shell', open a new shell, and retry."
    }
    foreach ($executable in $commands) {
        $raw = & $executable --version --json 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $raw) {
            throw "CLI verification failed: '$executable' does not support --version --json. Repair with: uv tool install --force $tool==$ExpectedVersion"
        }
        try {
            $identity = ($raw -join "`n") | ConvertFrom-Json -ErrorAction Stop
        } catch {
            throw "CLI verification failed: '$executable' returned invalid version JSON. Repair with: uv tool install --force $tool==$ExpectedVersion"
        }
        if ($identity.version -ne $ExpectedVersion) {
            throw "CLI/service split: '$executable' reports '$($identity.version)' while the live service reports '$ExpectedVersion'. Repair with: uv tool install --force $tool==$ExpectedVersion"
        }
        Write-Host "Verified $executable -> Evermatter $($identity.version)"
    }
}

function Get-EvermatterListenerPidsForPort {
    param([int]$Port)

    try {
        $netstat = Get-Command netstat -ErrorAction Stop
    } catch {
        throw "Listener enumeration for port $Port is unavailable: $($_.Exception.Message)"
    }

    $previousExitCode = $global:LASTEXITCODE
    $global:LASTEXITCODE = 0
    try {
        $lines = @(& $netstat -ano -p tcp 2>$null)
        $exitCode = $global:LASTEXITCODE
    } catch {
        throw "Listener enumeration for port $Port failed: $($_.Exception.Message)"
    } finally {
        $global:LASTEXITCODE = $previousExitCode
    }
    if ($netstat.CommandType -eq 'Application' -and $exitCode -ne 0) {
        throw "Listener enumeration for port $Port failed with exit code $exitCode."
    }

    $pids = @()
    foreach ($line in $lines) {
        $fields = @(([string]$line).Trim() -split '\s+')
        if ($fields.Count -lt 2 -or $fields[0] -ne 'TCP') { continue }
        if ($fields[1] -notmatch ":$Port$") { continue }
        if ($fields.Count -lt 4 -or $fields[3] -ne 'LISTENING') { continue }
        $candidate = 0
        if ($fields.Count -lt 5 -or -not [int]::TryParse($fields[-1], [ref]$candidate) -or $candidate -le 0) {
            throw "Listener enumeration for port $Port found a LISTENING socket without an attributable process id."
        }
        $pids += $candidate
    }
    return @($pids | Sort-Object -Unique)
}

function Get-EvermatterConfiguredListenerPids {
    param([string]$ServiceName = "exomem")

    $endpoint = Get-EvermatterServiceEndpoint -ServiceName $ServiceName
    return @(Get-EvermatterListenerPidsForPort -Port $endpoint.Port)
}

$script:EvermatterTransitionReceiptTool = Join-Path $PSScriptRoot "service-transition-receipt.py"

function Get-EvermatterTransitionReceiptPath {
    param([string]$ServiceName = "exomem")

    if ($ServiceName -notmatch '^[A-Za-z0-9_.@-]+$') {
        throw "Service identity is invalid for a transition receipt."
    }
    $root = if ($env:EVERMATTER_TRANSITION_RECEIPT_ROOT) {
        $env:EVERMATTER_TRANSITION_RECEIPT_ROOT
    } else {
        Join-Path (Get-EvermatterStateHome) "transitions"
    }
    if (-not [System.IO.Path]::IsPathFullyQualified($root)) {
        throw "Transition receipt root must be absolute."
    }
    return Join-Path ([System.IO.Path]::GetFullPath($root)) "$ServiceName.json"
}

function Invoke-EvermatterTransitionReceiptTool {
    param(
        [string]$PythonPath,
        [string[]]$Arguments
    )

    if (-not (Test-Path -LiteralPath $script:EvermatterTransitionReceiptTool -PathType Leaf)) {
        throw "Transition receipt tool is missing."
    }
    $command = @($PythonPath, $script:EvermatterTransitionReceiptTool) + $Arguments
    $result = Invoke-EvermatterNative -Quiet -CommandArgs $command
    if ($result.ExitCode -ne 0) {
        $detail = ($result.Lines -join " ").Trim()
        if (-not $detail) { $detail = "transition receipt operation failed" }
        throw $detail
    }
    return @($result.Lines)
}

function Get-EvermatterTransitionReceiptIdentityArguments {
    param(
        [string]$ServiceName,
        [string]$BindingPath,
        [string]$StateRoot,
        [string]$VaultPath,
        [int]$TargetPort
    )

    return @(
        "--path", (Get-EvermatterTransitionReceiptPath -ServiceName $ServiceName),
        "--service-id", $ServiceName,
        "--binding-path", $BindingPath,
        "--state-root", $StateRoot,
        "--vault", $VaultPath,
        "--target-port", [string]$TargetPort
    )
}

function New-EvermatterTransitionReceipt {
    param(
        [string]$PythonPath,
        [string]$ServiceName,
        [string]$BindingPath,
        [string]$StateRoot,
        [string]$VaultPath,
        [int]$Port,
        [int]$TargetPort,
        [int]$WorkerPid,
        [int[]]$ListenerPids = @()
    )

    $identityParameters = @{
        ServiceName = $ServiceName; BindingPath = $BindingPath; StateRoot = $StateRoot
        VaultPath = $VaultPath; TargetPort = $TargetPort
    }
    $identity = Get-EvermatterTransitionReceiptIdentityArguments @identityParameters
    $arguments = @("create") + $identity + @(
        "--port", [string]$Port, "--worker-pid", [string]$WorkerPid
    )
    foreach ($listenerPid in @($ListenerPids)) {
        $arguments += @("--listener-pid", [string]$listenerPid)
    }
    Invoke-EvermatterTransitionReceiptTool -PythonPath $PythonPath -Arguments $arguments | Out-Null
    return Read-EvermatterTransitionReceipt -PythonPath $PythonPath @identityParameters
}

function Read-EvermatterTransitionReceipt {
    param(
        [string]$PythonPath,
        [string]$ServiceName,
        [string]$BindingPath,
        [string]$StateRoot,
        [string]$VaultPath,
        [int]$TargetPort
    )

    $identity = Get-EvermatterTransitionReceiptIdentityArguments `
        -ServiceName $ServiceName `
        -BindingPath $BindingPath `
        -StateRoot $StateRoot `
        -VaultPath $VaultPath `
        -TargetPort $TargetPort
    $lines = Invoke-EvermatterTransitionReceiptTool -PythonPath $PythonPath -Arguments (@("verify") + $identity + @("--json"))
    try {
        return (($lines -join "`n") | ConvertFrom-Json -ErrorAction Stop)
    } catch {
        throw "Transition receipt verifier returned invalid JSON."
    }
}

function Set-EvermatterTransitionReceiptPhase {
    param(
        [string]$PythonPath,
        [string]$ServiceName,
        [string]$BindingPath,
        [string]$StateRoot,
        [string]$VaultPath,
        [int]$TargetPort,
        [string]$Phase,
        [int[]]$ObservedPids = @()
    )

    $identityParameters = @{
        ServiceName = $ServiceName; BindingPath = $BindingPath; StateRoot = $StateRoot
        VaultPath = $VaultPath; TargetPort = $TargetPort
    }
    $arguments = @("phase") + (Get-EvermatterTransitionReceiptIdentityArguments @identityParameters) + @("--phase", $Phase)
    foreach ($observedPid in @($ObservedPids)) {
        if ($observedPid) { $arguments += @("--observed-pid", [string]$observedPid) }
    }
    Invoke-EvermatterTransitionReceiptTool -PythonPath $PythonPath -Arguments $arguments | Out-Null
}

function Publish-EvermatterFailedTransitionReceipt {
    param(
        [string]$PythonPath,
        [string]$ServiceName,
        [string]$BindingPath,
        [string]$StateRoot,
        [string]$VaultPath,
        [int]$TargetPort,
        [int]$ObservedWorkerPid = 0
    )

    $identity = @{
        PythonPath = $PythonPath; ServiceName = $ServiceName; BindingPath = $BindingPath
        StateRoot = $StateRoot; VaultPath = $VaultPath; TargetPort = $TargetPort
    }
    $receipt = Read-EvermatterTransitionReceipt @identity
    $observedPids = @(@($ObservedWorkerPid) | Where-Object { $_ })
    if (@("starting", "started") -contains [string]$receipt.phase) {
        $proofPhase = [string]$receipt.phase
        foreach ($port in @($receipt.port, $receipt.target_port) | Where-Object { $_ } | Select-Object -Unique) {
            $observedPids += @(Get-EvermatterListenerPidsForPort -Port $port)
        }
        $observedPids = @($observedPids | Where-Object { $_ } | Select-Object -Unique)
        Set-EvermatterTransitionReceiptPhase @identity -Phase $proofPhase -ObservedPids $observedPids
        $receipt = Read-EvermatterTransitionReceipt @identity
        foreach ($observedPid in $observedPids) {
            if (@($receipt.proof_pids) -notcontains $observedPid) {
                throw "The durable failed-start process proof is incomplete; the receipt remains non-resumable."
            }
        }
        Set-EvermatterTransitionReceiptPhase @identity -Phase "failed"
    } else {
        $observedPids = @($observedPids | Where-Object { $_ } | Select-Object -Unique)
        Set-EvermatterTransitionReceiptPhase @identity -Phase "failed" -ObservedPids $observedPids
    }
    return Read-EvermatterTransitionReceipt @identity
}

function Remove-EvermatterTransitionReceipt {
    param(
        [string]$PythonPath,
        [string]$ServiceName,
        [string]$BindingPath,
        [string]$StateRoot,
        [string]$VaultPath,
        [int]$TargetPort
    )

    $identity = Get-EvermatterTransitionReceiptIdentityArguments `
        -ServiceName $ServiceName `
        -BindingPath $BindingPath `
        -StateRoot $StateRoot `
        -VaultPath $VaultPath `
        -TargetPort $TargetPort
    Invoke-EvermatterTransitionReceiptTool -PythonPath $PythonPath -Arguments (@("clear") + $identity) | Out-Null
}

function Get-EvermatterServiceWorkerPid {
    <#
    .SYNOPSIS
      Return the pid of the interpreter the service actually runs, or 0.
    .DESCRIPTION
      NSSM is the service process; the Python worker is its child, and the child
      is what holds loaded code. Returns 0 rather than throwing whenever the
      service is stopped, the platform is not Windows, or CIM is unavailable, so
      callers can treat 0 as "no baseline" instead of handling an exception.
    #>
    param([string]$ServiceName = "exomem")

    if ($env:OS -ne "Windows_NT") { return 0 }
    $childPid = 0
    try {
        $service = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'" -ErrorAction Stop
    } catch {
        $service = $null
    }
    if ($service -and $service.ProcessId) {
        try {
            $child = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($service.ProcessId)" -ErrorAction Stop |
                Select-Object -First 1
            if ($child) { $childPid = [int]$child.ProcessId }
        } catch {
            $childPid = 0
        }
    }
    if ($childPid) { return $childPid }

    # Ordinary deploy tokens may read the service registry and control the SCM
    # while CIM child enumeration is denied. The bound TCP listener remains a
    # closed observable: a unique pid on the service's configured port is the
    # worker to capture. Ambiguous or unreadable output stays a refusal (0).
    try {
        $pids = @(Get-EvermatterConfiguredListenerPids -ServiceName $ServiceName)
    } catch {
        return 0
    }
    if ($pids.Count -ne 1) { return 0 }
    return [int]$pids[0]
}

function Assert-EvermatterServiceStopped {
    <#
    .SYNOPSIS
      Prove that the service is stopped and its Python worker pid is gone.
    .DESCRIPTION
      The state-root migration lock is invisible to legacy releases.  A
      successful stop command is therefore not migration authority: the SCM
      state and the actual child process must both be absent before any wheel
      is replaced or legacy state is copied.
    #>
    param(
        [string]$ServiceName = "exomem",
        [int]$Before = 0,
        [int]$After = 0,
        [int[]]$CapturedPids = @(),
        [int[]]$Ports = @()
    )

    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service -or $service.Status -ne 'Stopped') {
        $observed = if ($service) { [string]$service.Status } else { "missing" }
        throw "Service '$ServiceName' is not proven stopped (SCM state: $observed). Offline state migration is refused."
    }
    if (-not $CapturedPids.Count) {
        $CapturedPids = @($Before, $After) | Where-Object { $_ } | Select-Object -Unique
    }
    if (-not $CapturedPids.Count) {
        throw "Service '$ServiceName' has no captured pre-stop worker pid. Offline state migration cannot prove the legacy writer is gone."
    }
    foreach ($captured in @($CapturedPids) | Where-Object { $_ } | Select-Object -Unique) {
        $oldWorker = Get-Process -Id $captured -ErrorAction SilentlyContinue
        if ($oldWorker) {
            throw "Service '$ServiceName' reports stopped but captured worker pid $captured is still alive. Offline state migration is refused."
        }
    }
    foreach ($port in @($Ports) | Where-Object { $_ } | Select-Object -Unique) {
        $listeners = @(Get-EvermatterListenerPidsForPort -Port $port)
        if ($listeners.Count) {
            throw "Service '$ServiceName' is stopped but listener port $port is still owned by pid(s): $($listeners -join ', '). Offline state migration is refused."
        }
    }
    Write-Host "Service stopped and every captured process pid is gone: $ServiceName"
}

function Assert-EvermatterStoppedResumeAuthority {
    <# Prove an explicitly requested recovery of a transition already left stopped. #>
    param(
        [string]$ServiceName = "exomem",
        [Parameter(Mandatory = $true)]
        [object]$Receipt
    )

    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service -or $service.Status -ne 'Stopped') {
        $observed = if ($service) { [string]$service.Status } else { "missing" }
        throw "Service '$ServiceName' is not proven stopped (SCM state: $observed). Stopped-transition recovery is refused."
    }
    if (-not $Receipt -or $Receipt.service_id -ne $ServiceName) {
        throw "An exact durable transition receipt is required. Stopped-transition recovery is refused."
    }
    if (@("starting", "started") -contains [string]$Receipt.phase) {
        throw "The transition receipt records an incomplete start with no complete process proof. Stopped-transition recovery is refused."
    }
    foreach ($captured in @($Receipt.proof_pids) | Select-Object -Unique) {
        if ($captured -and (Get-Process -Id $captured -ErrorAction SilentlyContinue)) {
            throw "Service '$ServiceName' reports stopped but captured transition pid $captured is still alive. Stopped-transition recovery is refused."
        }
    }
    foreach ($port in @($Receipt.port, $Receipt.target_port) | Where-Object { $_ } | Select-Object -Unique) {
        $listeners = @(Get-EvermatterListenerPidsForPort -Port $port)
        if ($listeners.Count -ne 0) {
            throw "Service '$ServiceName' is stopped but listener port $port is still owned by pid(s): $($listeners -join ', '). Stopped-transition recovery is refused."
        }
    }
    Write-Host "Explicit stopped-transition recovery authority proven: $ServiceName"
}

function Test-EvermatterProcessTreeMembership {
    <# Prove that CandidatePid is RootPid or one of its descendants. #>
    param(
        [int]$RootPid,
        [int]$CandidatePid,
        [int]$MaxDepth = 64
    )

    if ($RootPid -le 0 -or $CandidatePid -le 0 -or $MaxDepth -le 0) { return $false }
    $currentPid = $CandidatePid
    $childCreatedAt = $null
    $seen = @{}
    foreach ($depth in 1..$MaxDepth) {
        if ($currentPid -le 0 -or $seen.ContainsKey($currentPid)) { return $false }
        $seen[$currentPid] = $true
        try {
            $process = Get-CimInstance Win32_Process `
                -Filter "ProcessId=$currentPid" `
                -ErrorAction Stop | Select-Object -First 1
        } catch {
            return $false
        }
        if (-not $process) { return $false }
        try {
            $createdAt = [datetime]$process.CreationDate
        } catch {
            return $false
        }
        if (-not $createdAt) { return $false }
        if ($childCreatedAt -and $createdAt -gt $childCreatedAt) { return $false }
        if ($currentPid -eq $RootPid) { return $true }
        $childCreatedAt = $createdAt
        $currentPid = [int]$process.ParentProcessId
    }
    return $false
}

function Assert-EvermatterListenerOwnedByWorker {
    param(
        [string]$ServiceName = "exomem",
        [int]$WorkerPid,
        [int]$TimeoutSec = 60
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
        $listeners = @(Get-EvermatterConfiguredListenerPids -ServiceName $ServiceName)
        if ($listeners.Count -eq 1) {
            $listenerPid = [int]$listeners[0]
            $currentWorkerPid = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
            $belongsToTree = $listenerPid -eq $WorkerPid -or (
                Test-EvermatterProcessTreeMembership -RootPid $WorkerPid -CandidatePid $listenerPid
            )
            if ($currentWorkerPid -eq $WorkerPid -and $belongsToTree) {
                $confirmedWorkerPid = Get-EvermatterServiceWorkerPid -ServiceName $ServiceName
                $confirmedListeners = @(Get-EvermatterConfiguredListenerPids -ServiceName $ServiceName)
                if (
                    $confirmedWorkerPid -ne $WorkerPid -or
                    $confirmedListeners.Count -ne 1 -or
                    [int]$confirmedListeners[0] -ne $listenerPid
                ) {
                    throw "The configured listener or service worker changed during process-tree ownership proof."
                }
                Write-Host "Configured listener belongs to the selected worker process tree: $WorkerPid -> $listenerPid"
                return
            }
        }
        if ($listeners.Count -ne 0) {
            throw "The configured listener is not owned by the newly selected service worker process tree rooted at pid $WorkerPid."
        }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)
    throw "The newly selected service worker pid $WorkerPid never bound the configured listener."
}

function Wait-EvermatterHealthVersion {
    param(
        [string]$HealthUrl,
        [string]$ExpectedVersion,
        [int]$TimeoutSec = 60
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $observed = $null
    do {
        try {
            $response = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 5 -ErrorAction Stop
            $observed = [string]$response.version
            if ($observed -eq $ExpectedVersion) { return $response }
        } catch {
            $observed = $null
        }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)
    throw "The live health version '$observed' does not equal target interpreter version '$ExpectedVersion'."
}

function Assert-EvermatterConfiguredPortUnbound {
    param(
        [string]$ServiceName = "exomem",
        [int]$Port = 0
    )

    $listeners = if ($Port) {
        @(Get-EvermatterListenerPidsForPort -Port $Port)
    } else {
        @(Get-EvermatterConfiguredListenerPids -ServiceName $ServiceName)
    }
    if ($listeners.Count -ne 0) {
        throw "The configured service listener is already owned by pid(s): $($listeners -join ', '). Offline initialization is refused."
    }
    Write-Host "Configured service listener is unbound: $ServiceName"
}

function Assert-EvermatterServiceRestarted {
    <#
    .SYNOPSIS
      Fail when a deploy reports success without the worker process changing.
    .DESCRIPTION
      `/health` reports `importlib.metadata.version("exomem")`, read from disk at
      request time with no relation to the code the running interpreter loaded.
      So when `uv pip install` swapped the wheel under a live process, /health
      served the new version while the interpreter still ran the old one -- and
      worse, a mixed-version process, because modules imported lazily after the
      swap came from the new wheel.

      That makes every version-vs-version gate blind by construction: both
      `install-info --json` and `/health` read the same distribution metadata, so
      comparing them compares disk with disk. The worker's process identity is
      the only observable that separates "restarted onto the new code" from
      "still running the old code".

      A pid of 0 means "not observed". An unknown baseline degrades to a warning,
      because refusing a deploy for lack of a baseline would strand any box where
      the probe is unavailable; a *known* baseline that did not change is fatal.
    #>
    param(
        [int]$Before = 0,
        [int]$After = 0,
        [string]$ServiceName = "exomem"
    )

    if (-not $After) {
        throw "Service '$ServiceName' has no running worker process after the restart. Nothing is serving the deployed version; check logs\service.err.log."
    }
    if (-not $Before) {
        Write-Warning "No pre-restart worker pid was observed, so this run can only assert that a worker is running now (pid $After), not that it restarted onto the new code."
        return
    }
    if ($After -eq $Before) {
        throw "Service '$ServiceName' is still running the same worker process (pid $After) that was live before the upgrade. The wheel on disk changed but the interpreter did not reload it, so /health now reports the new version from disk metadata while the process serves the old code. Restart the service and re-verify."
    }
    Write-Host "Worker process restarted: pid $Before -> $After"
}

function Get-EvermatterLogDir {
    <#
    .SYNOPSIS
      Return the log directory the app actually writes to, or $null.
    .DESCRIPTION
      Ask `logging_config.resolve_log_dir()` rather than deriving a second
      constant here. #569 moved logs off `<repo>/logs` for wheel installs, and a
      script that kept its own copy of the old path pruned and tailed a directory
      nothing writes to -- reporting "No log file at ..." while the service
      logged normally somewhere else.

      Resolution runs in this process, so it sees this process's EVERMATTER_LOG_DIR.
      That matches the service whenever the variable is unset in both (the common
      case) or set identically; it is the same assumption the doctor check makes.
    #>
    param([string]$PythonPath)

    if (-not $PythonPath -or -not (Test-Path $PythonPath)) { return $null }
    $out = & $PythonPath -c "from exomem.logging_config import resolve_log_dir; print(resolve_log_dir())" 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $dir = ($out | Select-Object -First 1)
    if (-not $dir) { return $null }
    return $dir.Trim()
}

function Test-EvermatterAcceleratedTorch {
    <#
    .SYNOPSIS
      True when the torch installed in an interpreter is an accelerator build.
    .DESCRIPTION
      Read the local version tag from distribution metadata, never by importing
      torch: the probe must stay fast and must not fail on a broken ML stack.
      Default PyPI wheels carry no local tag, which on Windows means CPU-only.

      This exists because the deploy accelerator gate read `.accelerated` off
      `install-info --json`, which has never emitted that key. The property was
      always $null, `[bool]$null` is $false, and the guard documented as "a hard
      failure by default" could not fire at all. `/health` does expose it, but
      only while the service is up -- and the gate has to run mid-deploy, so it
      cannot depend on that.
    #>
    param([string]$PythonPath)

    $version = Get-EvermatterTorchVersion -PythonPath $PythonPath
    if (-not $version) { return $false }
    foreach ($tag in @("+cu", "+rocm", "+xpu")) {
        if ($version.Contains($tag)) { return $true }
    }
    return $false
}

function Get-EvermatterTorchVersion {
    <#
    .SYNOPSIS
      Return the torch version string from distribution metadata, or $null.
    #>
    param([string]$PythonPath)

    if (-not $PythonPath -or -not (Test-Path $PythonPath)) { return $null }
    $out = & $PythonPath -c "import importlib.metadata as m; print(m.version('torch'))" 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $version = ($out | Select-Object -First 1)
    if (-not $version) { return $null }
    return $version.Trim()
}

function Get-EvermatterServiceStatus {
    <# The service's state as Get-Service reports it ("Running", "Stopped", ...), or "" when it is not
       registered. Read through Get-Service as the rest of these scripts do: nssm's own status output
       is SERVICE_RUNNING-style text, written UTF-16 when redirected. #>
    param([string]$Name)
    $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if (-not $service) { return "" }
    return [string]$service.Status
}

function Wait-EvermatterNssmServiceState {
    param([string]$Name, [string]$Target, [int]$TimeoutSec = 30)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
        if ((Get-EvermatterServiceStatus -Name $Name) -eq $Target) { return $true }
        Start-Sleep -Milliseconds 200
    } while ((Get-Date) -lt $deadline)
    return ((Get-EvermatterServiceStatus -Name $Name) -eq $Target)
}

function New-EvermatterDirectoryLink {
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][string]$Target)
    $type = if ($IsWindows) { "Junction" } else { "SymbolicLink" }
    New-Item -ItemType $type -Path $Path -Target $Target | Out-Null
}

function Get-EvermatterRegistryKeyNode {
    <# Copy one registry key's values and subkeys into plain hashtables, preserving value kinds. #>
    param([Parameter(Mandatory)]$Key)

    $node = @{ Entries = @{}; Subkeys = @{} }
    foreach ($name in $Key.GetValueNames()) {
        $node["Entries"][$name] = @{
            Value = $Key.GetValue($name, $null, "DoNotExpandEnvironmentNames")
            Kind = [string]$Key.GetValueKind($name)
        }
    }
    foreach ($subkeyName in $Key.GetSubKeyNames()) {
        $subkey = $Key.OpenSubKey($subkeyName, $false)
        if ($null -eq $subkey) { throw "could not open registry subkey $subkeyName" }
        try {
            $node["Subkeys"][$subkeyName] = Get-EvermatterRegistryKeyNode -Key $subkey
        } finally {
            $subkey.Close()
        }
    }
    return $node
}

function Get-EvermatterServiceParameterValues {
    param([Parameter(Mandatory)][string]$ServiceName)
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    $item = Get-Item -Path $key -ErrorAction Stop
    return Get-EvermatterRegistryKeyNode -Key $item
}

function ConvertTo-EvermatterMovedValue {
    param($Value, [Parameter(Mandatory)][string]$From, [Parameter(Mandatory)][string]$To)
    if ($Value -is [string]) {
        return [regex]::Replace($Value, "(?i)" + [regex]::Escape($From) + '(?=[\\/"''<;\s]|$)', $To.Replace('$', '$$'))
    }
    if ($Value -is [array]) { return ,[string[]]@($Value | ForEach-Object { ConvertTo-EvermatterMovedValue -Value $_ -From $From -To $To }) }
    return $Value
}

function ConvertTo-EvermatterMovedParameterNode {
    param([Parameter(Mandatory)][hashtable]$Node, [Parameter(Mandatory)][string]$From, [Parameter(Mandatory)][string]$To)
    foreach ($entry in @($Node["Entries"].GetEnumerator())) {
        $Node["Entries"][$entry.Key].Value = ConvertTo-EvermatterMovedValue -Value $entry.Value.Value -From $From -To $To
    }
    foreach ($entry in @($Node["Subkeys"].GetEnumerator())) {
        $Node["Subkeys"][$entry.Key] = ConvertTo-EvermatterMovedParameterNode -Node $entry.Value -From $From -To $To
    }
    return $Node
}

function Write-EvermatterRegistryKeyNode {
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][hashtable]$Node)

    New-Item -Path $Path -Force | Out-Null
    foreach ($entry in $Node["Entries"].GetEnumerator()) {
        New-ItemProperty -Path $Path -Name $entry.Key -Value $entry.Value.Value -PropertyType $entry.Value.Kind -Force | Out-Null
    }
    foreach ($entry in $Node["Subkeys"].GetEnumerator()) {
        Write-EvermatterRegistryKeyNode -Path (Join-Path $Path $entry.Key) -Node $entry.Value
    }
}

function Set-EvermatterServiceParameterValues {
    param([Parameter(Mandatory)][string]$ServiceName, [Parameter(Mandatory)][hashtable]$Node)
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    Write-EvermatterRegistryKeyNode -Path $key -Node $Node
}

function Invoke-EvermatterInstallNameMove {
    param(
        [Parameter(Mandatory)][string]$NssmPath,
        [switch]$Undo,
        [string]$Root = ""
    )
    $src = if ($Undo) { "evermatter" } else { "exomem" }
    $dst = if ($Undo) { "exomem" } else { "evermatter" }
    $base = if ($Root) { $Root } else {
        if ($env:ProgramData) { $env:ProgramData } elseif ($env:ALLUSERSPROFILE) { $env:ALLUSERSPROFILE } else { "C:" + "\ProgramData" }
    }
    $srcDir = Join-Path $base $src
    $dstDir = Join-Path $base $dst
    $srcService = Get-Service -Name $src -ErrorAction SilentlyContinue
    $dstService = Get-Service -Name $dst -ErrorAction SilentlyContinue
    if ($srcService -and $dstService) {
        Write-Host 'Both the exomem and evermatter services are registered: a move was interrupted. For an interrupted move to the new names, check that evermatter runs and finish with `nssm remove exomem confirm`; for an interrupted move back, check that exomem runs and finish with `nssm remove evermatter confirm`.'
        return 1
    }
    if (-not $srcService -or $dstService) {
        Write-Host "Cannot move this install: the source service is not registered alone."
        return 1
    }
    # The receipt is keyed by the service name and names its paths, so the transition must finish first.
    if (Test-Path -LiteralPath (Get-EvermatterTransitionReceiptPath -ServiceName $src)) {
        Write-Host "Cannot move this install: a failed install transition is waiting to resume. Finish it with -ResumeStoppedTransition, then ask for the move again."
        return 1
    }
    $objectName = [string](& $NssmPath get $src ObjectName 2>$null)
    if ($objectName -notmatch 'LocalSystem') {
        Write-Host "Cannot move this install: the service does not run as LocalSystem, so its account cannot be copied."
        return 1
    }
    if ($Undo) {
        $oldLink = Get-Item -LiteralPath $dstDir -Force -ErrorAction SilentlyContinue
        if (-not $oldLink -or -not $oldLink.LinkType) {
            Write-Host "This install was not moved from the old names, so there is nothing to undo."
            return 1
        }
    } elseif ((Test-Path -LiteralPath $dstDir) -and -not (Get-Item -LiteralPath $dstDir -Force).LinkType) {
        Write-Host "Cannot move this install: destination already exists: $dstDir"
        return 1
    }
    $actions = @()
    $createdDst = $false
    try {
        $wasRunning = ((Get-EvermatterServiceStatus -Name $src) -eq "Running")
        if ($wasRunning) {
            & $NssmPath stop $src | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "could not stop the service; nothing moved" }
            if (-not (Wait-EvermatterNssmServiceState -Name $src -Target "Stopped")) {
                throw "could not stop the service; nothing moved"
            }
        }
        if ($Undo) {
            $reverse = Get-Item -LiteralPath $dstDir -Force -ErrorAction SilentlyContinue
            if ($reverse -and $reverse.LinkType) {
                Remove-Item -LiteralPath $dstDir -Force
                $actions += @{Kind="link"; Path=$dstDir; Target=([string]$reverse.Target)}
            }
            if (Test-Path -LiteralPath $srcDir) {
                [IO.Directory]::Move($srcDir, $dstDir)
                $actions += @{Kind="move"; Source=$dstDir; Target=$srcDir}
            }
        } else {
            $reverse = Get-Item -LiteralPath $dstDir -Force -ErrorAction SilentlyContinue
            if ($reverse -and $reverse.LinkType) {
                Remove-Item -LiteralPath $dstDir -Force
                $actions += @{Kind="link"; Path=$dstDir; Target=([string]$reverse.Target)}
            }
            if (Test-Path -LiteralPath $srcDir) {
                [IO.Directory]::Move($srcDir, $dstDir)
                $actions += @{Kind="move"; Source=$dstDir; Target=$srcDir}
                New-EvermatterDirectoryLink -Path $srcDir -Target $dstDir
                $actions += @{Kind="newlink"; Path=$srcDir}
            }
        }
        $application = [string](& $NssmPath get $src Application)
        & $NssmPath install $dst $application | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not register the renamed service" }
        $createdDst = $true
        $values = Get-EvermatterServiceParameterValues -ServiceName $src
        $values = ConvertTo-EvermatterMovedParameterNode -Node $values -From $srcDir -To $dstDir
        Set-EvermatterServiceParameterValues -ServiceName $dst -Node $values
        foreach ($property in @("Start", "Description", "DisplayName")) {
            $value = [string](& $NssmPath get $src $property 2>$null)
            if ($value) {
                if ($property -eq "DisplayName" -and $value -eq $src) { $value = $dst }
                & $NssmPath set $dst $property $value | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "could not copy service setting $property" }
            }
        }
        $acl = (& sc.exe sdshow $src | Where-Object { $_ -match '^D:' } | Select-Object -First 1)
        if ($acl) {
            & sc.exe sdset $dst $acl | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "could not copy the service security descriptor" }
        }
        if ($wasRunning) {
            & $NssmPath start $dst | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "the renamed service did not start" }
            if (-not (Wait-EvermatterNssmServiceState -Name $dst -Target "Running")) { throw "the renamed service did not start" }
            $settleMs = if ($script:EvermatterInstallNameMoveSettleMs) { [int]$script:EvermatterInstallNameMoveSettleMs } else { 2000 }
            Start-Sleep -Milliseconds $settleMs
            if ((Get-EvermatterServiceStatus -Name $dst) -ne "Running") { throw "the renamed service did not stay running" }
        }
        & $NssmPath remove $src confirm | Out-Null
        if ($LASTEXITCODE -ne 0 -or (Get-Service -Name $src -ErrorAction SilentlyContinue)) { throw "could not remove the source service" }
        if ($Undo) { Write-Host "Moved this install back to the old names." } else {
            Write-Host "Moved this install to the new names."
            Write-Host "Undo: pwsh -File scripts/install-service.ps1 -UndoMoveToNewNames"
        }
        return 0
    } catch {
        $rollbackErrors = @()
        if ($createdDst) {
            & $NssmPath stop $dst 2>$null | Out-Null
            & $NssmPath remove $dst confirm 2>$null | Out-Null
            if ($LASTEXITCODE -ne 0) {
                $rollbackErrors += "the renamed service could not be removed"
            } elseif (Get-Service -Name $dst -ErrorAction SilentlyContinue) {
                $rollbackErrors += "the renamed service is still registered"
            }
        }
        $reversedActions = @($actions)
        [array]::Reverse($reversedActions)
        foreach ($action in $reversedActions) {
            try {
                if ($action.Kind -eq "newlink" -and (Test-Path -LiteralPath $action.Path)) { Remove-Item -LiteralPath $action.Path -Force }
                elseif ($action.Kind -eq "move" -and (Test-Path -LiteralPath $action.Source)) { [IO.Directory]::Move($action.Source, $action.Target) }
                elseif ($action.Kind -eq "link" -and -not (Test-Path -LiteralPath $action.Path)) { New-EvermatterDirectoryLink -Path $action.Path -Target $action.Target }
            } catch { $rollbackErrors += $_.Exception.Message }
        }
        if ($wasRunning) {
            & $NssmPath start $src 2>$null | Out-Null
            $startExit = $LASTEXITCODE
            if (($startExit -ne 0) -or -not (Wait-EvermatterNssmServiceState -Name $src -Target "Running")) {
                $rollbackErrors += "the original service did not restart"
            }
        }
        if ($rollbackErrors) {
            Write-Host "The move failed and rollback also failed: $($rollbackErrors -join '; '). The service is stopped."
            return 2
        }
        Write-Host "The move failed at activation: $($_.Exception.Message). Everything was put back, and the install runs under its old names."
        return 1
    }
}
