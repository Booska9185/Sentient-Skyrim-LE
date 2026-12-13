param()
$ErrorActionPreference = "Stop"
$game = "C:\BETHESDA MODDING\Steam\steamapps\common\skyrim"
$built = Join-Path $PSScriptRoot "build\SkyrimLEAIChat.dll"
$destDir = Join-Path $game "Data\SKSE\Plugins"
New-Item -ItemType Directory -Force -Path $destDir | Out-Null
Copy-Item -Force -LiteralPath $built -Destination (Join-Path $destDir "SkyrimLEAIChat.dll")
Write-Host "Installed $destDir\SkyrimLEAIChat.dll"
