# Start the stand-in Micro850 on 127.0.0.1:5020 with a fresh run id.
# Usage:  .\run_fake_plc.ps1                                     (sequencer, endless, bench timings)
#         .\run_fake_plc.ps1 -Cycles 20 -FaultEvery 5 -TimeScale 0.2
#         .\run_fake_plc.ps1 -Replay data\recorded\cell_log_2026-11-04.csv -Speed 4
param(
    [string]$RunId = "",
    [int]$Cycles = 0,
    [int]$FaultEvery = 0,
    [double]$TimeScale = 1.0,
    [double]$BridgeLatency = 0.15,
    [string[]]$Replay = @(),
    [double]$Speed = 1.0,
    [int]$Port = 5020
)
$py = Join-Path $env:USERPROFILE "venvs\wafercell\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Error "venv missing: python -m venv $env:USERPROFILE\venvs\wafercell; then pip install -r requirements.txt"; exit 1 }
$script = Join-Path $PSScriptRoot "sim\fake_plc.py"
$common = @("--port", $Port)
if ($RunId) { $common += @("--run-id", $RunId) }
if ($Replay.Count -gt 0) {
    & $py $script @common --replay @Replay --speed $Speed
} else {
    & $py $script @common --cycles $Cycles --fault-every $FaultEvery --time-scale $TimeScale --bridge-latency $BridgeLatency
}
