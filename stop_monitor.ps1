$ErrorActionPreference = "SilentlyContinue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ServerScript = Join-Path $ScriptDir "server.py"
$PidFile = Join-Path $ScriptDir "server.pid"

$stopped = @()
if (Test-Path $PidFile) {
    $raw = (Get-Content $PidFile | Select-Object -First 1)
    if ($raw -match '^\d+$') {
        $p = Get-Process -Id ([int]$raw)
        if ($p) {
            Stop-Process -Id $p.Id -Force
            $stopped += $p.Id
        }
    }
    Remove-Item $PidFile -Force
}

$others = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object {
        $_.CommandLine -and (
            $_.CommandLine.IndexOf($ServerScript, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -or
            $_.CommandLine -like "*quota-monitor*server.py*"
        )
    }
foreach ($o in $others) {
    Stop-Process -Id ([int]$o.ProcessId) -Force
    $stopped += [int]$o.ProcessId
}

if ($stopped.Count -gt 0) {
    Write-Host "Stopped Quota Monitor (PID: $($stopped -join ', '))." -ForegroundColor Green
} else {
    Write-Host "Quota Monitor is not running." -ForegroundColor Yellow
}
