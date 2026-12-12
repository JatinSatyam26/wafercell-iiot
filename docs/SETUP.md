# Full setup: cloud, live pipeline, AI assistant, real cell

Back to the [README](../README.md). Run every command from the repository root, after the install step in the README. `$py` is the venv Python: `$py = "$env:USERPROFILE\venvs\wafercell\Scripts\python.exe"`.

## 1. Cloud setup (once)

1. **Neon** (neon.tech, free). Create a project with a database `wafercell`. Put its owner connection string (pooling off) in `.env`
   as `NEON_OWNER_URL`. Then run the command below. It creates the schema and three logins: `ingest_rw` can write, while `grafana_ro` and `mcp_ro` can only read. Their URLs are written into `.env`:
   ```powershell
   & $py tools\setup_cloud_db.py --db neon --roles
   ```
2. **Azure IoT Hub** (Azure for Students). Install the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli-windows), then:
   ```powershell
   az login
   .\tools\setup_azure.ps1 -Location northcentralus   # student subscriptions only allow some regions
   ```
   This creates a free F1 hub with the devices `edge01` (the real cell) and `sim01` (the simulator), each with its own key. It also creates a
   receive-only policy `ingest-read`, which the ingestor uses, and a consumer group. The keys go straight into `.env` and are never shown on screen.
3. **Grafana Cloud** (free). Create a service account with the Admin role and generate a token. Then run the commands below. The first stores the token from a hidden prompt; the second creates the data source and the dashboard:
   ```powershell
   & $py tools\set_secret.py GRAFANA_SA_TOKEN
   & $py tools\set_secret.py GRAFANA_STACK_URL       # https://<stack>.grafana.net
   & $py tools\setup_grafana.py
   ```

## 2. Run the whole pipeline live

```powershell
.\demo\run_live_demo.ps1 -Sim standin      # this repo's stand-in PLC; it presses START by itself
.\demo\run_live_demo.ps1                   # with the cell's own plc_sim.py + bridges (-CellScripts <folder>)
```

This opens the ingestor (Azure → Neon), the simulator and the edge (`sim01` → Azure). In Grafana, pick **Edge = sim01**
and **Last 15 minutes**. A cycle appears in the tables and timelines a second or two after it ends. The ingestor
prints `received / inserted / duplicates / rejected` and the edge-to-database latency every 10 s.

## 3. Ask the AI assistant (MCP)

```powershell
python -m venv $env:USERPROFILE\venvs\wafercell_mcp
& $env:USERPROFILE\venvs\wafercell_mcp\Scripts\python.exe -m pip install -r assistant\requirements.txt
```

Add it to Claude Desktop (`claude_desktop_config.json`), then restart the app:

```json
{ "mcpServers": { "wafercell": {
    "command": "C:\\Users\\<you>\\venvs\\wafercell_mcp\\Scripts\\python.exe",
    "args": ["<repo>\\assistant\\mcp_server.py"] } } }
```

Try *"Which cycles faulted on Dec 1 and why?"*, *"What was the availability between 21:00 and 23:00 UTC on Dec 1?"*
or *"Start the conveyor."* The assistant can only read. It connects as `mcp_ro`, every query runs in a READ ONLY transaction, and
none of its tools writes anything. A DELETE is refused both by the tool and by the database. For example,
`cycle_timeline("bench3-2026-12-01-c0007")` returns the cycle, its fault, and every event with the robot status words.
In summary:

```
fault: code 3 "wafer not detected in the carrier after the M1 Pro placed it (5 s grace)", at step 2
events: cycle_start -> wafer_start (yellow L1) -> state 1->2 (M1 placed, clear) -> fault 3 after 5.0 s -> reset
```

## 4. On the real cell (bench 3)

Connect the laptop's wired port to the cell LAN (static 192.168.10.100/24) and keep Wi-Fi for the Internet. Then:

```powershell
& $py edge\edge_node.py --plc-host 192.168.10.10 --plc-port 502 --broker azure --run-id bench3-<date> `
      --raw-log runs\bench3\<date>\raw_changes.jsonl
```

The edge only ever reads. The cell is operated as usual from its own HMI and bridges, by the cell's normal procedure.
`--raw-log` keeps every polled change, so the events can be rebuilt later with `tools/rederive.py`.

## Sample data

[`data/bench3/`](../data/bench3/README.md) holds all 504 events recorded on bench 3 (three days), one JSON object per line. Each event
carries the full register and coil snapshot it was derived from, so every number on the dashboard can be traced back to PLC values.
To load them into your own database through the pipeline:

```powershell
& $py tools\jsonl_to_outbox.py --out runs\bench3\events.sqlite data\bench3\2026-11-30\events.jsonl `
      data\bench3\2026-12-01\events.jsonl data\bench3\2026-12-03\events.jsonl
& $py cloud\cloud_ingest.py --broker azure                                              # one terminal
& $py edge\edge_node.py --outbox runs\bench3\events.sqlite --drain-only --broker azure  # another
```

`jsonl_to_outbox.py` keeps each event's published seq (give the files in date order), so your database matches the
published files row for row, including the unused seq 181-191. The files of 2026-11-30 and 2026-12-01 were rebuilt from
the raw polls logged at the bench, with [`tools/rederive.py`](../tools/rederive.py); the 2026-12-03 file is what the edge sent
that day.
