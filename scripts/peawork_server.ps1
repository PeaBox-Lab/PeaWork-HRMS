<#
.SYNOPSIS
    Manages the PeaWork HRMS local server as a hidden background process.

.DESCRIPTION
    Start/Stop/Status/Restart the uvicorn server recorded in data/peawork-server.pid.
    Only the recorded process is ever stopped; arbitrary listeners on port 8090
    are left alone.
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Start', 'Stop', 'Status', 'Restart')]
    [string]$Action,

    [string]$BindHost = '127.0.0.1',
    [int]$Port = 8090
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$dataDir = Join-Path $root 'data'
$pidFile = Join-Path $dataDir 'peawork-server.pid'
$outLog = Join-Path $dataDir 'peawork-server.log'
$errLog = Join-Path $dataDir 'peawork-server.err.log'

New-Item -ItemType Directory -Force -Path $dataDir | Out-Null


function Get-RecordedProcess {
    if (-not (Test-Path $pidFile)) {
        return $null
    }
    $raw = (Get-Content -Path $pidFile -Raw -ErrorAction SilentlyContinue)
    if ([string]::IsNullOrWhiteSpace($raw)) {
        return $null
    }
    $value = $raw.Trim()
    if ($value -notmatch '^\d+$') {
        return $null
    }
    return Get-Process -Id ([int]$value) -ErrorAction SilentlyContinue
}


function Test-PeaWorkHealth {
    try {
        $uri = "http://$($BindHost):$($Port)/health/live"
        $response = Invoke-WebRequest -Uri $uri -UseBasicParsing -TimeoutSec 2
        return ($response.StatusCode -eq 200)
    }
    catch {
        return $false
    }
}


function Stop-ProcessTree {
    param([int]$ProcessId)
    # The venv python.exe is a redirector that spawns the real interpreter.
    # /T terminates the recorded process and all of its children.
    & taskkill.exe /PID $ProcessId /T /F 2>&1 | Out-Null
}


function Stop-PeaWorkServer {
    $process = Get-RecordedProcess
    if ($null -eq $process) {
        Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
        Write-Output 'PeaWork is not running.'
        return
    }
    Stop-ProcessTree -ProcessId $process.Id
    Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
    Write-Output "PeaWork stopped (PID $($process.Id))."
}


function Start-PeaWorkServer {
    if (-not (Test-Path $venvPython)) {
        throw 'PeaWork is not installed. Run install.bat first.'
    }

    $process = Get-RecordedProcess
    if ($null -ne $process -and (Test-PeaWorkHealth)) {
        Write-Output "PeaWork is already running (PID $($process.Id))."
        return
    }
    if ($null -ne $process) {
        Stop-ProcessTree -ProcessId $process.Id
        Start-Sleep -Milliseconds 500
    }

    $arguments = @(
        '-m', 'uvicorn', 'peawork.main:app',
        '--host', $BindHost,
        '--port', "$Port"
    )

    $launched = Start-Process `
        -FilePath $venvPython `
        -ArgumentList $arguments `
        -WorkingDirectory $root `
        -WindowStyle Hidden `
        -PassThru `
        -RedirectStandardOutput $outLog `
        -RedirectStandardError $errLog

    Set-Content -Path $pidFile -Value $launched.Id -NoNewline
    Write-Output "PeaWork started in the background (PID $($launched.Id))."
    Write-Output "URL: http://$($BindHost):$($Port)"
    Write-Output "Logs: $outLog"
}


switch ($Action) {
    'Start' { Start-PeaWorkServer }
    'Stop' { Stop-PeaWorkServer }
    'Restart' {
        Stop-PeaWorkServer
        Start-PeaWorkServer
    }
    'Status' {
        $process = Get-RecordedProcess
        $healthy = Test-PeaWorkHealth
        if ($null -ne $process -and $healthy) {
            Write-Output "PeaWork is running (PID $($process.Id)) at http://$($BindHost):$($Port)."
        }
        elseif ($null -ne $process) {
            Write-Output "PeaWork process $($process.Id) is alive but not responding on port $Port."
        }
        else {
            Write-Output 'PeaWork is not running.'
        }
    }
}
