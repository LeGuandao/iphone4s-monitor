param(
    [int]$Port = 18490,
    [switch]$Demo,
    [string]$JsonFile = "",
    [string]$AgyBin = "",
    [string]$MagpieBin = ""
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ServerScript = Join-Path $ScriptDir "server.py"
$PidFile = Join-Path $ScriptDir "server.pid"
$PortPattern = '--port\s+' + [regex]::Escape([string]$Port) + '(\s|$)'

if ($Demo -and $JsonFile) {
    Write-Error "-Demo and -JsonFile cannot be used together."
    exit 1
}

function Resolve-FilePath([string]$PathValue) {
    if (-not $PathValue) {
        return ""
    }
    if ([System.IO.Path]::IsPathRooted($PathValue)) {
        return $PathValue
    }
    if (Test-Path -LiteralPath $PathValue) {
        return (Resolve-Path -LiteralPath $PathValue).Path
    }
    return [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $PathValue))
}

function Resolve-BinPath([string]$PathValue) {
    if (-not $PathValue) {
        return ""
    }
    if (Test-Path -LiteralPath $PathValue) {
        return (Resolve-Path -LiteralPath $PathValue).Path
    }
    return $PathValue
}

$JsonFile = Resolve-FilePath $JsonFile
$AgyBin = Resolve-BinPath $AgyBin
$MagpieBin = Resolve-BinPath $MagpieBin

function Get-RunningServerPid {
    if (Test-Path $PidFile) {
        $raw = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($raw -match '^\d+$') {
            $proc = Get-Process -Id ([int]$raw) -ErrorAction SilentlyContinue
            if ($proc) {
                $procInfo = Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.Id)" -ErrorAction SilentlyContinue
                if ($procInfo -and $procInfo.CommandLine -and $procInfo.CommandLine -match $PortPattern) {
                    return $proc.Id
                }
            }
        }
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }
    $existing = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and (
                $_.CommandLine.IndexOf($ServerScript, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -or
                $_.CommandLine -like "*quota-monitor*server.py*"
            ) -and
            $_.CommandLine -match $PortPattern
        } |
        Select-Object -First 1
    if ($existing) {
        return [int]$existing.ProcessId
    }
    return $null
}

$runningPid = Get-RunningServerPid
if (-not $runningPid) {
    $pythonCmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $pythonCmd) {
        $pythonCmd = Get-Command python.exe -ErrorAction SilentlyContinue
    }
    if (-not $pythonCmd) {
        Write-Error "Python executable not found in PATH."
        exit 1
    }

    $serverArgs = @("`"$ServerScript`"", "--port", "$Port")
    if ($Demo) {
        $serverArgs += "--demo"
    }
    if ($JsonFile) {
        $serverArgs += @("--json-file", "`"$JsonFile`"")
    }
    if ($AgyBin) {
        $serverArgs += @("--agy-bin", "`"$AgyBin`"")
    }
    if ($MagpieBin) {
        $serverArgs += @("--magpie-bin", "`"$MagpieBin`"")
    }

    $proc = Start-Process -FilePath $pythonCmd.Source `
        -ArgumentList $serverArgs `
        -WorkingDirectory $ScriptDir `
        -WindowStyle Hidden `
        -PassThru
    $runningPid = $proc.Id
    Set-Content -Path $PidFile -Value $runningPid -Encoding ASCII

    $ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Milliseconds 400
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) {
                $ready = $true
                break
            }
        } catch {
        }
    }
    if (-not $ready) {
        Write-Warning "Server process started (PID $runningPid), but /health did not respond in time."
    } else {
        Write-Host "Quota Monitor started in background (PID: $runningPid)." -ForegroundColor Green
    }
} else {
    Set-Content -Path $PidFile -Value $runningPid -Encoding ASCII
    Write-Host "Quota Monitor is already running (PID: $runningPid)." -ForegroundColor Yellow
}

$modeText = "live (auto-detect; falls back to demo when no CLI is available)"
if ($Demo) {
    $modeText = "demo"
} elseif ($JsonFile -or $env:QUOTA_MONITOR_JSON_FILE) {
    $modeText = "json-file"
}

$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object {
        $_.IPAddress -ne "127.0.0.1" -and
        $_.IPAddress -notlike "169.254.*" -and
        $_.PrefixOrigin -ne "WellKnown"
    } |
    Sort-Object { if ($_.InterfaceAlias -match "WLAN|Wi-Fi") { 0 } else { 1 } }

Write-Host ""
Write-Host "Data mode : $modeText"
Write-Host "Local URL : http://127.0.0.1:$Port"
foreach ($ip in $ips) {
    Write-Host "LAN URL   : http://$($ip.IPAddress):$Port  ($($ip.InterfaceAlias))"
}

$fwRule = Get-NetFirewallPortFilter -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -eq "$Port" -and $_.Protocol -eq "TCP" } |
    Select-Object -First 1
if (-not $fwRule) {
    Write-Host ""
    Write-Host "[Firewall Notice] No explicit inbound rule detected for TCP $Port." -ForegroundColor Yellow
    Write-Host "If iPhone 4s cannot connect over Wi-Fi, run this in an elevated PowerShell/CMD:"
    Write-Host "  netsh advfirewall firewall add rule name=`"iPhone4s Quota Monitor $Port`" dir=in action=allow protocol=TCP localport=$Port profile=private"
}
