# Live demo without the bench: a simulated cell drives the whole pipeline.
#
#   .\demo\run_live_demo.ps1                    # the cell's own bench-3 simulator (plc_sim.py + 3 bridges)
#   .\demo\run_live_demo.ps1 -Sim standin       # no cell files needed: this repo's sim/fake_plc.py
#                                               # (it plays the PLC program, the bridges and the operator)
#   .\demo\run_live_demo.ps1 -Broker local      # no Azure: a local MQTT test broker instead
#
# Opens one window per process:
#   1 broker      tools/local_broker.py             only with -Broker local: MQTT on 127.0.0.1:1883
#   2 cloud       cloud/cloud_ingest.py             Azure IoT Hub (Event Hub endpoint, receive-only key) -> Neon
#   3 PLC (sim)   plc_sim.py / sim/fake_plc.py      PLC program on 127.0.0.1:5020 (plc_sim: type "start" there)
#   4-6 bridges   m1/pro600/vision_bridge.py --sim  only with -Sim cell: no robots, no camera
#   8 camera      tools/stand_in_camera.py          only with -Sim cell: SYNTHETIC frames of the simulated wafer
#                                                   (the edge photographs each wafer, runs the tape model on it and
#                                                   uploads it through IoT Hub; -ImageModel "" turns the AI off)
#   7 edge        edge/edge_node.py --edge-id sim01 read-only Modbus -> outbox -> MQTT/TLS -> Azure IoT Hub
#                                                   (device sim01 with its own key)
# Then watch Grafana (Edge = sim01, Last 15 minutes) and ask Claude Desktop (MCP server "wafercell").
# The robot bridges are by Alonso Preciado Martinez; plc_sim.py and the vision bridge are by him and Jatin Satyam. They are not in this repo.
# Close the windows to stop. Nothing here can reach the real cell: everything binds to 127.0.0.1 and
# the bridges run with --sim.
param(
    [string]$CellScripts = "$env:USERPROFILE\OneDrive\03_projects\IIOT Prof Ameri Work\bench3_run_2026-11-30",
    [string]$EdgeId = "sim01",
    [string]$RunId = ("sim-" + (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHHmmssZ")),
    [string]$Wafers = "blue,green",
    [ValidateSet("azure", "local")][string]$Broker = "azure",
    [ValidateSet("cell", "standin")][string]$Sim = "cell",
    [string]$ImageModel = "$env:USERPROFILE\OneDrive\03_projects\IIOT Prof Ameri Work\bench3_run_2026-11-30\tape_view\tools\isaac\perception\models\tape_cls.onnx"
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$py = Join-Path $env:USERPROFILE "venvs\wafercell\Scripts\python.exe"      # pipeline venv
$cell = Join-Path $env:USERPROFILE "venvs\cell_bench3\Scripts\python.exe"  # the cell's own scripts
$need = if ($Sim -eq "cell") { @($py, $cell, (Join-Path $CellScripts "plc_sim.py")) } else { @($py) }
foreach ($p in $need) {
    if (-not (Test-Path $p)) { Write-Error "missing: $p"; exit 1 }
}

function Open-Window([string]$title, [string]$dir, [string]$cmd) {
    $full = "`$host.UI.RawUI.WindowTitle = '$title'; Set-Location -LiteralPath '$dir'; $cmd"
    Start-Process powershell -ArgumentList @('-NoExit', '-NoProfile', '-Command', $full) | Out-Null
    Start-Sleep -Milliseconds 800
}

if ($Broker -eq "local") {
    Open-Window "1 broker" $repo "& '$py' tools\local_broker.py"
    Start-Sleep -Seconds 2
}
Open-Window "2 cloud ingest" $repo "& '$py' cloud\cloud_ingest.py --broker $Broker --db neon-ingest"
if ($Sim -eq "cell") {
    Open-Window "3 PLC simulator - type start" $CellScripts "& '$cell' plc_sim.py --wafers $Wafers"
    Start-Sleep -Seconds 2
    Open-Window "4 M1 bridge (sim)" $CellScripts "& '$cell' m1_bridge.py --sim"
    Open-Window "5 Pro 600 bridge (sim)" $CellScripts "& '$cell' pro600_bridge.py --sim"
    Open-Window "6 vision bridge (sim)" $CellScripts "& '$cell' vision_bridge.py --sim"
    Open-Window "8 stand-in camera (synthetic)" $repo "& '$py' tools\stand_in_camera.py"
} else {
    Open-Window "3 stand-in PLC (starts by itself)" $repo "& '$py' sim\fake_plc.py --time-scale 0.5 --cycle-gap 20 --quiet"
    Start-Sleep -Seconds 2
}
$images = ""
if ($Sim -eq "cell") {
    $images = " --camera-url http://127.0.0.1:8080/snapshot.jpg"
    if ($ImageModel -and (Test-Path $ImageModel)) { $images += " --image-model '$ImageModel'" }
}
Open-Window "7 edge $EdgeId" $repo "& '$py' edge\edge_node.py --edge-id $EdgeId --run-id $RunId --plc-host 127.0.0.1 --plc-port 5020 --broker $Broker$images"

if ($Sim -eq "cell") { Write-Host "Started run $RunId. In window 3 type: start   (reload restocks the yellow rack; help lists commands)" }
else { Write-Host "Started run $RunId. The stand-in presses START by itself every cycle." }
Write-Host "Grafana: Edge = $EdgeId, time range Last 15 minutes."
