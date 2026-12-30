param([string]$Zip)
# Applies a new ParkWise.zip over this folder. Your database (app.db) and venv are never touched.
#   .\scripts\update.ps1                    uses the newest ParkWise*.zip in Downloads
#   .\scripts\update.ps1 -Zip "C:\path\x.zip"
if (-not $Zip) {
    $latest = Get-ChildItem "$env:USERPROFILE\Downloads\ParkWise*.zip" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $latest) { Write-Host "No ParkWise*.zip found in Downloads."; exit 1 }
    $Zip = $latest.FullName
}
$tmp = Join-Path $env:TEMP "parkwise_update"
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
Expand-Archive -Path $Zip -DestinationPath $tmp -Force
Copy-Item "$tmp\ParkWise\*" (Split-Path $PSScriptRoot) -Recurse -Force
Remove-Item $tmp -Recurse -Force
Write-Host "Updated from $Zip. If the app is running in debug mode it reloads by itself; otherwise restart it."
