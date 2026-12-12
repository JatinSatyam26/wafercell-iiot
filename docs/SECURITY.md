# Security, limits and earlier tests

Back to the [README](../README.md).

- Modbus TCP has no authentication; anyone on the cell LAN could write to the PLC. This project does not change that.
  It adds one client that cannot write: [`modbus_ro.py`](../wafercell/modbus_ro.py) has no write method, and only FC01/FC03 are sent.
  **Packet check:** a 91-minute pktmon capture of port 502 on the laptop during the bench-3 run of 2026-11-30 was counted
  per TCP connection with [`tools/count_modbus_fc.py`](../tools/count_modbus_fc.py). It held 24 client connections to the PLC.
  The edge node's two connections (matched by its read pattern, its start time and its poll count: 45,223 FC01 reads against
  45,291 polls in `edge.log`) carried only FC01 and FC03. The capture also holds 26 FC05 and 30 FC06 writes. All of them came on
  other connections from the same laptop, namely the cell's own robot bridges and HMI, which are meant to write. That is the
  cell's normal control path, and this project adds nothing to it.
- North of the edge, every connection is outbound over TLS. Each device has its own key, and the ingestor's key can only
  receive. The three database logins have least privilege. Secrets live only in `.env`, which is git-ignored.
- Wafer images sit in a private Blob container (no public access). The edge can only upload through the hub with its
  device identity, and readers use a read-only container link kept in `.env`.
- The Azure F1 tier allows 8,000 messages a day, so the edge's heartbeat is 60 s. The edge-to-database latency computed
  in the database includes the clock offset between the laptop and Neon (about 0.5 s). The figure measured on the laptop is the one reported above.
- On bench 3, fault 3 (wafer left on the pocket rim) was intermittent with the same code and taught points. Its cause
  was not found and is not claimed here.

## Earlier tests

**Ingestor outage, offline (2026-11-30).** Stand-in PLC → edge → local broker → ingestor → local PostgreSQL, with the ingestor
killed for 15 s. The local broker did not keep the session, so 27 events did not arrive at first.
`cell.ingest_status` listed them as missing, [`tools/repair_gaps.py`](../tools/repair_gaps.py) had the edge resend them, and
all 149 arrived with none duplicated. With Azure IoT Hub, the hub keeps messages for a day and the ingestor re-reads from the
oldest one, so no repair step is needed.

**Broker outage, offline (2026-11-30).** The broker was stopped for 20 s mid-run. The edge held 32 events in its outbox and resent
them, and the subscriber received all 105 once each, in order.

**Polling capture vs ground truth** (stand-in, [`tools/capture_check.py`](../tools/capture_check.py)): at 50 ms, 263 of 279
register and coil transitions were caught (94.3 %). The misses are the PLC's one-scan acknowledge steps, which the edge labels as
`inferred_skipped`.
