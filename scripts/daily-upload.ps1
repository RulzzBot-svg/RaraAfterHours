# Run one private automated video. Schedule this script with Windows Task Scheduler.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
python main.py --auto --upload
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
