# Polling-error campaign for the term paper (2026-12-02).
# One stand-in PLC (sim/fake_plc.py, 127.0.0.1:5020, writes rejected) runs 120 STARTs with motion
# time-scaled x0.1 (handshake dwells at bench values) and a fault every 6th START. Four read-only
# pollers (tools/capture_check.py, FC01/FC03 only) watch it at once at 100, 250, 500 and 1000 ms;
# each is scored against the simulator's ground-truth log when the run ends.
$ErrorActionPreference = "Stop"
$repo = Resolve-Path "$PSScriptRoot\..\.."
$py = Join-Path $env:USERPROFILE "venvs\wafercell\Scripts\python.exe"
$dir = $PSScriptRoot
$truth = Join-Path $dir "truth.jsonl"

$plc = Start-Process $py -ArgumentList @("sim\fake_plc.py", "--run-id", "campaign_2026-12-02", "--truth-log", "`"$truth`"",
    "--cycles", "120", "--time-scale", "0.1", "--cycle-gap", "3", "--fault-every", "6", "--fault-hold", "4",
    "--seed", "7", "--start-delay", "6", "--quiet", "--exit-when-done") `
    -WorkingDirectory $repo -PassThru -NoNewWindow -RedirectStandardOutput "$dir\plc.out.txt" -RedirectStandardError "$dir\plc.err.txt"
Start-Sleep -Seconds 3
$pollers = foreach ($ms in 100, 250, 500, 1000) {
    Start-Process $py -ArgumentList @("tools\capture_check.py", "--poll-ms", "$ms", "--truth", "`"$truth`"",
        "--out", "`"$dir\samples_$ms.jsonl`"") `
        -WorkingDirectory $repo -PassThru -NoNewWindow -RedirectStandardOutput "$dir\score_$ms.txt" -RedirectStandardError "$dir\poll_$ms.err.txt"
}
$plc.WaitForExit()
$pollers | ForEach-Object { $_.WaitForExit() }
"done: plc exit $($plc.ExitCode); pollers " + (($pollers | ForEach-Object { $_.ExitCode }) -join ",")
