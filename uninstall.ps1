<#
.SYNOPSIS
  Uninstaller for tokscale-budget on Windows (PowerShell 5.1 & 7+).
#>
[CmdletBinding()]
param(
    [ValidateSet("Auto", "CurrentUser", "AllUsers")]
    [string]$Scope = "Auto",

    [string]$TargetUser = "",
    [switch]$PurgeData,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$PluginName = "tokscale-budget"

function Write-Info([string]$Msg) { Write-Host "[tokscale-budget] $Msg" -ForegroundColor Cyan }

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $enc)
}

function Remove-PathEntry([string]$Dir, [ValidateSet("User", "Machine")][string]$Target) {
    $current = [Environment]::GetEnvironmentVariable("Path", $Target)
    if (-not $current) { return }
    $parts = $current.Split(";") | Where-Object { $_ -and $_.Trim() -ne "" -and ($_.TrimEnd("\") -ine $Dir.TrimEnd("\")) }
    [Environment]::SetEnvironmentVariable("Path", ($parts -join ";"), $Target)
}

$IsAdmin = Test-IsAdministrator
$TargetHome = $env:USERPROFILE
if ($TargetUser) {
    if (-not $IsAdmin -and ($TargetUser -ine $env:USERNAME)) {
        throw "Targeting another user requires running PowerShell as Administrator."
    }
    $TargetHome = Join-Path (Split-Path $env:USERPROFILE -Parent) $TargetUser
}

$PluginDir = Join-Path $TargetHome ".gemini\config\plugins\$PluginName"
$AgyDir = Join-Path $TargetHome ".gemini\antigravity-cli"
$SettingsFile = Join-Path $AgyDir "settings.json"
$DataDir = Join-Path $AgyDir $PluginName

Write-Info "Target home: $TargetHome"
if ($DryRun) {
    Write-Info "[DryRun] Would remove $PluginDir, clean tokscale-budget statusLine/title in $SettingsFile, remove managed agy-usage.cmd shim$(if ($PurgeData) { ", and purge $DataDir" })."
    exit 0
}

if (Test-Path $PluginDir) {
    Remove-Item -Recurse -Force $PluginDir
    Write-Info "Removed $PluginDir"
}

if (Test-Path $SettingsFile) {
    $raw = Get-Content -Raw -Encoding UTF8 $SettingsFile
    if ($raw -and $raw.Trim()) {
        $parsed = $raw | ConvertFrom-Json
        $settings = @{}
        $changed = $false
        foreach ($prop in $parsed.PSObject.Properties) {
            if (($prop.Name -in @("statusLine", "title")) -and ($prop.Value.command -like "*tokscale-budget*")) {
                $changed = $true
                continue
            }
            $settings[$prop.Name] = $prop.Value
        }
        if ($changed) {
            $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
            Copy-Item -Path $SettingsFile -Destination (Join-Path $AgyDir "settings.json.bak.$stamp") -Force
            $tmp = "$SettingsFile.tmp.$PID"
            Write-Utf8NoBom $tmp (($settings | ConvertTo-Json -Depth 12) + "`n")
            Move-Item -Path $tmp -Destination $SettingsFile -Force
            Write-Info "Removed tokscale-budget entries from $SettingsFile"
        }
    }
}

$shimCandidates = @(
    @{ Dir = (Join-Path $env:LOCALAPPDATA "tokscale-budget\bin"); Target = "User" },
    @{ Dir = (Join-Path $env:ProgramFiles "tokscale-budget\bin"); Target = "Machine" }
)
foreach ($item in $shimCandidates) {
    $shim = Join-Path $item.Dir "agy-usage.cmd"
    if (Test-Path $shim) {
        $content = Get-Content -Raw $shim -ErrorAction SilentlyContinue
        if ($content -like "*Managed by tokscale-budget*") {
            if ($item.Target -eq "Machine" -and -not $IsAdmin) { continue }
            Remove-Item -Force $shim -ErrorAction SilentlyContinue
            Remove-PathEntry -Dir $item.Dir -Target $item.Target
            Write-Info "Removed shim: $shim"
        }
    }
}

if ($PurgeData -and (Test-Path $DataDir)) {
    Remove-Item -Recurse -Force $DataDir
    Write-Info "Purged data directory: $DataDir"
}

Write-Info "Uninstall complete. Restart 'agy' for changes to take effect."
