param(
    [string]$Serial = "",
    [switch]$UseLibusb = $true
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$repoRoot = Split-Path -Parent $project
$gradlew = Join-Path $repoRoot 'AionApp\gradlew.bat'
if (-not (Test-Path $gradlew)) {
    throw "Gradle wrapper not found at $gradlew"
}

$localProps = Join-Path $project 'local.properties'
$aionProps = Join-Path $repoRoot 'AionApp\local.properties'
if (-not (Test-Path $localProps) -and (Test-Path $aionProps)) {
    Copy-Item $aionProps $localProps
}

if ($UseLibusb) {
    $env:ADB_LIBUSB = '1'
}

& $gradlew -p $project assembleDebug
if ($LASTEXITCODE -ne 0) {
    throw 'AionPhoneBridge assembleDebug failed'
}

$apk = Join-Path $project 'app\build\outputs\apk\debug\app-debug.apk'
$adbArgs = @()
if ($Serial) { $adbArgs += @('-s', $Serial) }

& adb @adbArgs push $apk /data/local/tmp/aion_phone_bridge.apk
if ($LASTEXITCODE -ne 0) { throw 'APK push failed' }
& adb @adbArgs shell pm install -r -t /data/local/tmp/aion_phone_bridge.apk
$rc = $LASTEXITCODE
& adb @adbArgs shell rm -f /data/local/tmp/aion_phone_bridge.apk
if ($rc -ne 0) { throw 'APK install failed' }

& adb @adbArgs shell ime enable com.aion.phonebridge/.PhoneBridgeImeService
Write-Host 'AionPhoneBridge installed and enabled (system default keyboard preserved).'
