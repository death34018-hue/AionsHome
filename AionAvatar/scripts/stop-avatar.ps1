$ErrorActionPreference = 'Stop'

$AvatarDir = Split-Path -Parent $PSScriptRoot
$Port = 5173
$PidFile = Join-Path $AvatarDir '.avatar.pid'
$stoppedPids = New-Object System.Collections.Generic.List[int]

function Stop-ProcessTree {
    param([int]$TargetPid)
    $existing = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if (-not $existing) {
        return $false
    }
    & taskkill.exe /PID $TargetPid /T /F 2>$null | Out-Null
    if (-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)) {
        return $true
    }
    try {
        Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue
    } catch {
        # ignore
    }
    return -not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)
}

if (Test-Path -LiteralPath $PidFile) {
    $rawPid = (Get-Content -LiteralPath $PidFile -Raw -ErrorAction SilentlyContinue)
    $pidVal = 0
    if ([int]::TryParse(($rawPid -replace '\s', ''), [ref]$pidVal) -and $pidVal -gt 0) {
        if (Stop-ProcessTree -TargetPid $pidVal) {
            if (-not $stoppedPids.Contains($pidVal)) {
                $stoppedPids.Add($pidVal)
            }
        }
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}

$listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listeners) {
    $ownerIds = $listeners | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($ownerPid in $ownerIds) {
        if ($ownerPid -le 0) { continue }
        $procInfo = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerPid" -ErrorAction SilentlyContinue
        if (-not $procInfo) { continue }
        $name = [string]$procInfo.Name
        $cmdLine = [string]$procInfo.CommandLine
        if ($name -ieq 'node.exe' -or $cmdLine -match 'vite|AionAvatar') {
            if (Stop-ProcessTree -TargetPid $ownerPid) {
                if (-not $stoppedPids.Contains($ownerPid)) {
                    $stoppedPids.Add($ownerPid)
                }
            }
        }
    }
}

if ($stoppedPids.Count -gt 0) {
    Write-Output ("AionAvatar stopped (PID: {0})." -f ($stoppedPids -join ', '))
} else {
    Write-Output "AionAvatar is not running."
}
exit 0
