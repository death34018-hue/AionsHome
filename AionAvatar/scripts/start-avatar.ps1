param(
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'

$AvatarDir = Split-Path -Parent $PSScriptRoot
$Port = 5173
$Url = "http://127.0.0.1:$Port"
$PidFile = Join-Path $AvatarDir '.avatar.pid'

function Test-PortListening {
    param([int]$TargetPort)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $TargetPort, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(200, $false)) {
            return $false
        }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
        $client.Dispose()
    }
}

if (Test-PortListening -TargetPort $Port) {
    Write-Output "AionAvatar is already running at $Url"
    if (-not $NoBrowser) {
        Start-Process $Url
    }
    exit 0
}

$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $nodeCmd) {
    Write-Error "Node.js not found in PATH. Please install Node.js first."
    exit 1
}
$nodePath = $nodeCmd.Source

$viteBin = Join-Path $AvatarDir 'node_modules\vite\bin\vite.js'
if (-not (Test-Path -LiteralPath $viteBin)) {
    Write-Output "[AionAvatar] Installing dependencies..."
    Push-Location -LiteralPath $AvatarDir
    try {
        & npm install
        if ($LASTEXITCODE -ne 0) {
            Write-Error "npm install failed (exit code $LASTEXITCODE)."
            exit 1
        }
    } finally {
        Pop-Location
    }
    if (-not (Test-Path -LiteralPath $viteBin)) {
        Write-Error "vite entry not found at $viteBin"
        exit 1
    }
}

$startup = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
$cmdLine = "`"$nodePath`" `"$viteBin`" --host 127.0.0.1 --port $Port"
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = $cmdLine
    CurrentDirectory = $AvatarDir
    ProcessStartupInformation = $startup
}
if ($res.ReturnValue -ne 0 -or -not $res.ProcessId) {
    Write-Error "Failed to launch detached AionAvatar process (ReturnValue=$($res.ReturnValue))."
    exit 1
}
$newPid = [int]$res.ProcessId
[System.IO.File]::WriteAllText($PidFile, "$newPid", [System.Text.UTF8Encoding]::new($false))

$deadline = (Get-Date).AddSeconds(12)
$listening = $false
while ((Get-Date) -lt $deadline) {
    if (-not (Get-Process -Id $newPid -ErrorAction SilentlyContinue)) {
        Write-Error "AionAvatar process exited prematurely (PID $newPid)."
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        exit 1
    }
    if (Test-PortListening -TargetPort $Port) {
        $listening = $true
        break
    }
    Start-Sleep -Milliseconds 250
}

if (-not $listening) {
    Write-Error "Timed out waiting for AionAvatar on $Url."
    exit 1
}

Write-Output "AionAvatar started in background (PID: $newPid) -> $Url"
if (-not $NoBrowser) {
    Start-Process $Url
}
exit 0
