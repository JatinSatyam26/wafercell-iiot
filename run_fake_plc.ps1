# Start the fake Micro850 on 127.0.0.1:5020 with a fresh run id.
# Usage:  .\run_fake_plc.ps1                      (endless, bench timings)
#         .\run_fake_plc.ps1 -RunId 2026-10-06-fake-250ms -Cycles 20 -FaultEvery 5
param(
    [string]$RunId = ((Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHHmmssZ") + "-fake"),
    [int]$Cycles = 0,
    [int]$FaultEvery = 0,
    [double]$TimeScale = 1.0,
    [double]$BridgeLatency = 0.15,
    [int]$Port = 5020
)
$py = Join-Path $env:USERPROFILE "venvs\wafercell\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Error "venv missing: python -m venv $env:USERPROFILE\venvs\wafercell; then pip install -r requirements.txt"; exit 1 }
& $py (Join-Path $PSScriptRoot "sim\fake_plc.py") --run-id $RunId --cycles $Cycles --fault-every $FaultEvery `
    --time-scale $TimeScale --bridge-latency $BridgeLatency --port $Port
