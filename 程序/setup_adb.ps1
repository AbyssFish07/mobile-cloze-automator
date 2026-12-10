$ErrorActionPreference = 'Stop'
$tools = Join-Path $PSScriptRoot '.tools'
$adb = Join-Path $tools 'platform-tools\adb.exe'
if (Test-Path -LiteralPath $adb) {
    & $adb --version
    exit 0
}
New-Item -ItemType Directory -Path $tools -Force > $null
$zip = Join-Path $tools 'platform-tools.zip'
Write-Output '正在下载 Google 官方 Android Platform Tools...'
Invoke-WebRequest -Uri 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' -OutFile $zip
Expand-Archive -LiteralPath $zip -DestinationPath $tools -Force
& $adb --version
