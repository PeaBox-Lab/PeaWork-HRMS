<#
.SYNOPSIS
    Creates desktop shortcuts for the hidden PeaWork HRMS launcher.

.DESCRIPTION
    Adds "PeaWork HRMS" (start in background, no console) and
    "PeaWork HRMS - Stop" shortcuts to the current user's desktop.
    Use -AllUsers to write to the public desktop instead (requires admin).
#>
param(
    [switch]$AllUsers
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$desktop = if ($AllUsers) {
    [Environment]::GetFolderPath('CommonDesktopDirectory')
}
else {
    [Environment]::GetFolderPath('Desktop')
}

if ([string]::IsNullOrWhiteSpace($desktop) -or -not (Test-Path $desktop)) {
    throw 'Could not locate the desktop folder.'
}

$wsh = New-Object -ComObject WScript.Shell
$launcher = Join-Path $root 'scripts\launch_peawork.vbs'
$manager = Join-Path $root 'scripts\peawork_server.ps1'
$python = Join-Path $root '.venv\Scripts\python.exe'

$icon = if (Test-Path $python) { "$python,0" } else { "$env:SystemRoot\System32\powershell.exe,0" }

function New-PeaWorkShortcut {
    param(
        [string]$Name,
        [string]$TargetPath,
        [string]$Arguments,
        [string]$Description
    )

    $path = Join-Path $desktop ($Name + '.lnk')
    $shortcut = $wsh.CreateShortcut($path)
    $shortcut.TargetPath = $TargetPath
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $root
    $shortcut.Description = $Description
    $shortcut.IconLocation = $icon
    $shortcut.Save()
    Write-Host "Created shortcut: $path"
}

$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

New-PeaWorkShortcut `
    -Name 'PeaWork HRMS' `
    -TargetPath $wscript `
    -Arguments ('"' + $launcher + '"') `
    -Description 'Start PeaWork HRMS in the background (no console window).'

New-PeaWorkShortcut `
    -Name 'PeaWork HRMS - Stop' `
    -TargetPath $powershell `
    -Arguments ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $manager + '" -Action Stop') `
    -Description 'Stop the background PeaWork HRMS server.'
