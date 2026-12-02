# Polling-error campaign, 2026-12-02

One run of the stand-in PLC (`sim/fake_plc.py`, 127.0.0.1:5020, writes rejected): 120 STARTs, a fault every 6th,
motion time-scaled x0.1 with handshake dwells at bench values. Four read-only pollers (`tools/capture_check.py`,
FC01/FC03 only) watched it at once at 100, 250, 500 and 1000 ms.

| Period | Transitions captured | Done state captured (predicted min(1, d/T)) | Timestamp error median / p95 |
|---|---|---|---|
| 100 ms | 92.3 % | 420 / 420 (100 %) | 50 / 96 ms |
| 250 ms | 88.0 % | 271 / 420 (64 %) | 122 / 238 ms |
| 500 ms | 83.5 % | 133 / 420 (32 %) | 234 / 471 ms |
| 1000 ms | 75.7 % | 71 / 420 (16 %) | 447 / 943 ms |

Write attempts seen by the stand-in: 0. Files: `truth.jsonl` (ground truth), `score_*.txt` (per-transition scores
from capture_check), `campaign_scores.json` and `fig3_campaign.png` (from `tools/campaign_figure.py`). The raw poll
samples (9 MB) are kept locally; rerun with `run_campaign.ps1` (outputs land next to it).
