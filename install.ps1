<#
.SYNOPSIS
  Automated installer for tokscale-budget on Windows (PowerShell 5.1 & 7+).
  Detects Administrator vs Standard User execution, handles UAC profile switching,
  skips broken Microsoft Store Python stubs, configures statusLine/title safely,
  and installs the `agy-usage` CLI shortcut.

.EXAMPLE
  irm https://raw.githubusercontent.com/justadudeinbulgaria/tokscale-budget/main/install.ps1 | iex

.EXAMPLE
  .\install.ps1 -WithTitle

.EXAMPLE
  .\install.ps1 -Scope CurrentUser -TargetUser alice
#>
[CmdletBinding()]
param(
    [ValidateSet("Auto", "CurrentUser", "AllUsers")]
    [string]$Scope = "Auto",

    [string]$TargetUser = "",
    [string]$Source = "",
    [switch]$NoStatusLine,
    [switch]$ReplaceStatusLine,
    [switch]$WithTitle,
    [switch]$NoShim,
    [switch]$NoPrewarm,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoUrlDefault = "https://github.com/justadudeinbulgaria/tokscale-budget"
$PluginName = "tokscale-budget"

function Write-Info([string]$Msg) { Write-Host "[tokscale-budget] $Msg" -ForegroundColor Cyan }
function Write-Warn([string]$Msg) { Write-Warning "[tokscale-budget] $Msg" }

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-HasAgyProfile([string]$HomePath) {
    if (-not $HomePath) { return $false }
    $agy = Join-Path $HomePath ".gemini\antigravity-cli"
    return (Test-Path (Join-Path $agy "settings.json")) `
        -or (Test-Path (Join-Path $agy "conversations")) `
        -or (Test-Path (Join-Path $agy "antigravity-oauth-token"))
}

function Find-RealPython {
    # Skip WindowsApps Microsoft Store alias stub by executing a version check
    $candidates = @(
        @{ Exe = "py";      Prefix = @("-3") },
        @{ Exe = "python";  Prefix = @() },
        @{ Exe = "python3"; Prefix = @() }
    )
    foreach ($c in $candidates) {
        $cmd = Get-Command $c.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($cmd.Source -like "*\Microsoft\WindowsApps\*") { continue }
        try {
            $argsList = @() + $c.Prefix + @("-c", "import sys; assert sys.version_info >= (3,9); print(sys.executable)")
            $out = & $cmd.Source @argsList 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $resolved = ($out | Select-Object -First 1).Trim()
                if (Test-Path $resolved) {
                    return $resolved
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $enc)
}

function Add-PathEntry([string]$Dir, [ValidateSet("User", "Machine")][string]$Target) {
    $current = [Environment]::GetEnvironmentVariable("Path", $Target)
    if (-not $current) { $current = "" }
    $parts = $current.Split(";") | Where-Object { $_ -and $_.Trim() -ne "" }
    $exists = $parts | Where-Object { $_.TrimEnd("\") -ieq $Dir.TrimEnd("\") }
    if (-not $exists) {
        $newPath = (($parts + $Dir) -join ";")
        [Environment]::SetEnvironmentVariable("Path", $newPath, $Target)
        Write-Info "Added $Dir to $Target PATH (open a new terminal to pick it up)."
    }
}

$IsAdmin = Test-IsAdministrator
$CurrentUserName = $env:USERNAME
$CurrentHome = $env:USERPROFILE

# Resolve target Windows user profile (accounting for UAC Administrator profile switching)
$TargetHome = $CurrentHome
$TargetAccount = $CurrentUserName
$SwitchingProfile = $false

if ($TargetUser) {
    if (-not $IsAdmin -and ($TargetUser -ine $CurrentUserName)) {
        throw "Targeting another Windows user ('$TargetUser') requires running PowerShell as Administrator."
    }
    $candidateHome = Join-Path (Split-Path $CurrentHome -Parent) $TargetUser
    if (-not (Test-Path $candidateHome)) {
        throw "Profile directory for user '$TargetUser' not found at: $candidateHome"
    }
    $TargetHome = $candidateHome
    $TargetAccount = $TargetUser
    if ($TargetUser -ine $CurrentUserName) { $SwitchingProfile = $true }
} elseif ($IsAdmin -and -not (Test-HasAgyProfile $CurrentHome)) {
    # Check if UAC elevated into a separate Administrator account while agy lives under another local user
    $usersRoot = Split-Path $CurrentHome -Parent
    $foundProfiles = @()
    if (Test-Path $usersRoot) {
        Get-ChildItem -Path $usersRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object {
            if ($_.FullName -ine $CurrentHome -and (Test-HasAgyProfile $_.FullName)) {
                $foundProfiles += $_
            }
        }
    }
    if ($foundProfiles.Count -eq 1) {
        $TargetHome = $foundProfiles[0].FullName
        $TargetAccount = $foundProfiles[0].Name
        $SwitchingProfile = $true
        Write-Warn "Running as Administrator ($CurrentUserName), but Antigravity CLI profile was detected under '$TargetAccount' ($TargetHome)."
        Write-Warn "Installing into '$TargetAccount''s profile and granting NTFS access to '$TargetAccount'. Pass -TargetUser $CurrentUserName to force the Admin profile."
    } elseif ($foundProfiles.Count -gt 1) {
        $names = ($foundProfiles | ForEach-Object { $_.Name }) -join ", "
        Write-Warn "Multiple Antigravity CLI user profiles detected ($names). Defaulting to $CurrentHome; pass -TargetUser <name> to target a specific user."
    }
}

if ($Scope -eq "AllUsers" -and -not $IsAdmin) {
    throw "-Scope AllUsers requires running PowerShell as Administrator."
}
$UseMachineShim = ($Scope -eq "AllUsers") -or ($Scope -eq "Auto" -and $IsAdmin -and -not $SwitchingProfile)

# Detect source (local repo vs GitHub URL)
$ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($Source) {
    $InstallSource = $Source
} elseif ($ScriptDir -and (Test-Path (Join-Path $ScriptDir "plugin.json"))) {
    $InstallSource = $ScriptDir
} else {
    $InstallSource = $RepoUrlDefault
}

# Verify prerequisites
$PythonExe = Find-RealPython
if (-not $PythonExe) {
    throw "Python 3.9+ was not found (WindowsApps Store stub was skipped). Install Python 3.9+ from https://www.python.org/ or 'winget install Python.Python.3.12'."
}

$AgyCmd = Get-Command "agy" -ErrorAction SilentlyContinue
if (-not $AgyCmd) {
    $fallbackAgy = Join-Path $TargetHome ".gemini\antigravity-cli\bin\agy.exe"
    if (Test-Path $fallbackAgy) {
        $AgyCmd = Get-Command $fallbackAgy -ErrorAction SilentlyContinue
    }
}
if (-not $AgyCmd) {
    Write-Warn "Antigravity CLI ('agy') was not found on PATH. Plugin files will still be staged."
}

$TokscaleCmd = Get-Command "tokscale" -ErrorAction SilentlyContinue
$NpxCmd = Get-Command "npx" -ErrorAction SilentlyContinue
if (-not $TokscaleCmd -and -not $NpxCmd) {
    Write-Warn "Neither 'tokscale' nor 'npx' (Node.js) was found. Install Node.js (winget install OpenJS.NodeJS.LTS) or 'npm i -g tokscale'."
}

$PluginDir = Join-Path $TargetHome ".gemini\config\plugins\$PluginName"
$AgyDir = Join-Path $TargetHome ".gemini\antigravity-cli"
$SettingsFile = Join-Path $AgyDir "settings.json"
$DataDir = Join-Path $AgyDir $PluginName
$ShimDir = if ($UseMachineShim) { Join-Path $env:ProgramFiles "tokscale-budget\bin" } else { Join-Path $env:LOCALAPPDATA "tokscale-budget\bin" }
$ShimPath = Join-Path $ShimDir "agy-usage.cmd"

Write-Info "Privileges:  $(if ($IsAdmin) { 'Administrator' } else { 'Standard User' }) ($CurrentUserName)"
Write-Info "Target:      $TargetAccount ($TargetHome)"
Write-Info "Python:      $PythonExe"
Write-Info "Source:      $InstallSource"
Write-Info "Plugin dir:  $PluginDir"
Write-Info "Settings:    $SettingsFile"
Write-Info "Data dir:    $DataDir"
Write-Info "CLI shim:    $(if ($NoShim) { 'disabled' } else { "$ShimPath (scope=$(if ($UseMachineShim) { 'Machine' } else { 'User' }))" })"
Write-Info "Status line: $(if ($NoStatusLine) { 'skipped' } else { "enabled (stack_with_default=$(-not $ReplaceStatusLine))" })"
Write-Info "Title bar:   $(if ($WithTitle) { 'enabled' } else { 'skipped' })"

if ($DryRun) {
    Write-Info "[DryRun] No files or PATH variables were modified."
    exit 0
}

New-Item -ItemType Directory -Force -Path (Split-Path $PluginDir -Parent) | Out-Null
New-Item -ItemType Directory -Force -Path $AgyDir, $DataDir | Out-Null

# 1. Stage plugin files
if ((Test-Path $InstallSource) -and (Test-Path (Join-Path $InstallSource "plugin.json"))) {
    Write-Info "Installing plugin from local directory: $InstallSource"
    if (Test-Path $PluginDir) { Remove-Item -Recurse -Force $PluginDir }
    New-Item -ItemType Directory -Force -Path $PluginDir | Out-Null
    Get-ChildItem -Path $InstallSource -Force | Where-Object { $_.Name -notin @(".git", "__pycache__") } | ForEach-Object {
        Copy-Item -Path $_.FullName -Destination (Join-Path $PluginDir $_.Name) -Recurse -Force
    }
    Get-ChildItem -Path $PluginDir -Directory -Recurse -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
} else {
    $gitCmd = Get-Command "git" -ErrorAction SilentlyContinue
    if ($AgyCmd -and -not $SwitchingProfile) {
        Write-Info "Installing plugin via 'agy plugin install $InstallSource'..."
        & $AgyCmd.Source plugin install $InstallSource
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "'agy plugin install' failed; falling back to git clone."
            if (-not $gitCmd) { throw "git is required for fallback installation." }
            if (Test-Path $PluginDir) { Remove-Item -Recurse -Force $PluginDir }
            & $gitCmd.Source clone --depth 1 $InstallSource $PluginDir
            Remove-Item -Recurse -Force (Join-Path $PluginDir ".git") -ErrorAction SilentlyContinue
        }
    } elseif ($gitCmd) {
        Write-Info "Cloning $InstallSource into $PluginDir..."
        if (Test-Path $PluginDir) { Remove-Item -Recurse -Force $PluginDir }
        & $gitCmd.Source clone --depth 1 $InstallSource $PluginDir
        Remove-Item -Recurse -Force (Join-Path $PluginDir ".git") -ErrorAction SilentlyContinue
    } else {
        Write-Info "Downloading archive from $InstallSource..."
        $zipUrl = "$($InstallSource.TrimEnd('/'))/archive/refs/heads/main.zip"
        $tmpZip = Join-Path $env:TEMP "tokscale-budget-$([Guid]::NewGuid().ToString('N')).zip"
        $tmpExtract = Join-Path $env:TEMP "tokscale-budget-$([Guid]::NewGuid().ToString('N'))"
        try {
            Invoke-WebRequest -Uri $zipUrl -OutFile $tmpZip -UseBasicParsing
            Expand-Archive -Path $tmpZip -DestinationPath $tmpExtract -Force
            $inner = Get-ChildItem -Path $tmpExtract -Directory | Select-Object -First 1
            if (Test-Path $PluginDir) { Remove-Item -Recurse -Force $PluginDir }
            Move-Item -Path $inner.FullName -Destination $PluginDir
        } finally {
            Remove-Item -Force $tmpZip -ErrorAction SilentlyContinue
            Remove-Item -Recurse -Force $tmpExtract -ErrorAction SilentlyContinue
        }
    }
}

# 2. Bind verified Python executable in installed mcp_config.json and hooks.json (avoids WindowsApps stub)
$mcpConfigPath = Join-Path $PluginDir "mcp_config.json"
if (Test-Path $mcpConfigPath) {
    $mcpObj = Get-Content -Raw -Encoding UTF8 $mcpConfigPath | ConvertFrom-Json
    $mcpObj.mcpServers.tokscale.command = $PythonExe
    Write-Utf8NoBom $mcpConfigPath ($mcpObj | ConvertTo-Json -Depth 10)
}
$hooksConfigPath = Join-Path $PluginDir "hooks.json"
if (Test-Path $hooksConfigPath) {
    $hooksObj = Get-Content -Raw -Encoding UTF8 $hooksConfigPath | ConvertFrom-Json
    $hooksObj.'tokscale-quota-guard'.PostInvocation[0].command = "`"$PythonExe`" ./scripts/quota_hook.py"
    Write-Utf8NoBom $hooksConfigPath ($hooksObj | ConvertTo-Json -Depth 10)
}

# 3. Safely update settings.json (backup + UTF-8 no-BOM atomic write)
if (-not $NoStatusLine -or $WithTitle) {
    Write-Info "Updating $SettingsFile (with backup)..."
    $settings = @{}
    if (Test-Path $SettingsFile) {
        $raw = Get-Content -Raw -Encoding UTF8 $SettingsFile
        if ($raw -and $raw.Trim()) {
            $parsed = $raw | ConvertFrom-Json
            foreach ($prop in $parsed.PSObject.Properties) {
                $settings[$prop.Name] = $prop.Value
            }
        }
        $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
        Copy-Item -Path $SettingsFile -Destination (Join-Path $AgyDir "settings.json.bak.$stamp") -Force
    }

    if (-not $NoStatusLine) {
        $settings["statusLine"] = @{
            type               = "command"
            command            = (Join-Path $PluginDir "scripts\statusline.cmd")
            stack_with_default = (-not $ReplaceStatusLine)
        }
    }
    if ($WithTitle) {
        $settings["title"] = @{
            type    = "command"
            command = (Join-Path $PluginDir "scripts\title.cmd")
        }
    }
    $tmpSettings = "$SettingsFile.tmp.$PID"
    Write-Utf8NoBom $tmpSettings (($settings | ConvertTo-Json -Depth 12) + "`n")
    Move-Item -Path $tmpSettings -Destination $SettingsFile -Force
}

# 4. Fix NTFS ACLs when Administrator installed into another user's profile
if ($SwitchingProfile -and $IsAdmin) {
    Write-Info "Granting NTFS ownership/access on plugin and settings to '$TargetAccount'..."
    & icacls $PluginDir /grant "${TargetAccount}:(OI)(CI)F" /T /Q | Out-Null
    & icacls $DataDir /grant "${TargetAccount}:(OI)(CI)F" /T /Q | Out-Null
    if (Test-Path $SettingsFile) {
        & icacls $SettingsFile /grant "${TargetAccount}:F" /Q | Out-Null
    }
}

# 5. Install agy-usage.cmd shim and update PATH
if (-not $NoShim) {
    New-Item -ItemType Directory -Force -Path $ShimDir | Out-Null
    $shimContent = @"
@echo off
rem Managed by tokscale-budget
"$PythonExe" "$PluginDir\scripts\usage_dashboard.py" %*
"@
    Write-Utf8NoBom $ShimPath $shimContent
    Add-PathEntry -Dir $ShimDir -Target $(if ($UseMachineShim) { "Machine" } else { "User" })
    Write-Info "Installed CLI dashboard shortcut: $ShimPath"
}

# 6. Pre-warm npx tokscale@latest cache (one-time)
if (-not $NoPrewarm -and -not $TokscaleCmd -and $NpxCmd) {
    Write-Info "Pre-warming local tokscale@latest npx cache (one-time)..."
    try {
        & $NpxCmd.Source --yes tokscale@latest --version *> $null
    } catch {
        Write-Warn "Could not pre-warm npx tokscale@latest; it will initialize on first run."
    }
}

# 7. Validate plugin
if ($AgyCmd) {
    Write-Info "Validating installed plugin..."
    & $AgyCmd.Source plugin validate --strict $PluginDir
}

Write-Host ""
Write-Info "Installation complete!"
if ($IsAdmin) {
    Write-Info "Administrator-mode notes:"
    Write-Info "  - Resolved real Python interpreter ($PythonExe), avoiding Windows Store stub."
    Write-Info "  - Installed shim under $ShimDir (Machine PATH=$(if ($UseMachineShim) { 'yes' } else { 'no' }))."
}
Write-Info "Next steps:"
Write-Info "  1. Restart 'agy' (or run '/skills reload' inside an open session)."
Write-Info "  2. Run '/usage-pro' or '/tokscale forecast' inside agy."
Write-Info "  3. Run 'agy-usage --watch' in a side terminal for a live auto-refreshing /usage dashboard."
