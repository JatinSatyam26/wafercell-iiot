"""Count Modbus/TCP function codes in a pcapng capture (no Wireshark needed).

Usage: python tools/count_modbus_fc.py <capture.pcapng> [--plc 192.168.10.10]

Reads every Ethernet/IPv4/TCP packet, keeps the ones to or from port 502, splits the
TCP payload into Modbus ADUs (MBAP header: transaction id, protocol id 0, length, unit id)
and counts the function code of each ADU by direction. Requests are packets whose
destination port is 502. pktmon may log one packet more than once; duplicates are
removed by (src, dst, sport, dport, tcp seq, payload).
"""
import argparse
import collections
import socket
import struct
import sys


def blocks(f):
    endian = "<"
    while True:
        head = f.read(8)
        if len(head) < 8:
            return
        btype, blen = struct.unpack(endian + "II", head)
        if btype == 0x0A0D0D0A:  # section header: learn byte order
            magic = f.read(4)
            endian = "<" if magic == b"\x4d\x3c\x2b\x1a" else ">"
            blen = struct.unpack(endian + "I", head[4:])[0]
            body = magic + f.read(blen - 12)
        else:
            body = f.read(blen - 8)
        yield btype, body[:-4], endian


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pcapng")
    ap.add_argument("--plc", default="192.168.10.10")
    a = ap.parse_args()

    linktypes = []
    fc = collections.Counter()
    seen = set()
    clients = collections.Counter()
    first = last = None
    pkts = 0
    per_conn = collections.defaultdict(collections.Counter)
    conn_span = {}
    conn_refs = collections.defaultdict(collections.Counter)
    with open(a.pcapng, "rb") as f:
        for btype, body, e in blocks(f):
            if btype == 0x0A0D0D0A:
                linktypes = []
            elif btype == 1:  # interface description
                linktypes.append(struct.unpack(e + "H", body[:2])[0])
            elif btype == 6:  # enhanced packet
                iface, th, tl, caplen, _ = struct.unpack(e + "IIIII", body[:20])
                data = body[20:20 + caplen]
                if linktypes[iface] != 1 or len(data) < 34:
                    continue
                eth = struct.unpack("!H", data[12:14])[0]
                off = 14
                if eth == 0x8100:
                    eth = struct.unpack("!H", data[16:18])[0]
                    off = 18
                if eth != 0x0800:
                    continue
                ip = data[off:]
                ihl = (ip[0] & 15) * 4
                if ip[9] != 6:
                    continue
                tot = struct.unpack("!H", ip[2:4])[0]
                src, dst = socket.inet_ntoa(ip[12:16]), socket.inet_ntoa(ip[16:20])
                tcp = ip[ihl:tot]
                sp, dp, seq = struct.unpack("!HHI", tcp[:8])
                if 502 not in (sp, dp):
                    continue
                payload = tcp[(tcp[12] >> 4) * 4:]
                key = (src, dst, sp, dp, seq, payload)
                if key in seen:
                    continue
                seen.add(key)
                pkts += 1
                ts = ((th << 32) | tl) / 1e6
                first = ts if first is None else min(first, ts)
                last = ts if last is None else max(last, ts)
                direction = "request" if dp == 502 else "response"
                if direction == "request":
                    clients[(src, dst)] += 1
                i = 0
                while i + 8 <= len(payload):
                    _tid, proto, length = struct.unpack("!HHH", payload[i:i + 6])
                    if proto != 0 or length < 2:
                        break
                    fc[(direction, src, dst, payload[i + 7])] += 1
                    if direction == "request":
                        conn = (src, sp)
                        per_conn[conn][payload[i + 7]] += 1
                        span = conn_span.setdefault(conn, [ts, ts])
                        span[0], span[1] = min(span[0], ts), max(span[1], ts)
                        if len(payload) >= i + 12:
                            ref = struct.unpack("!H", payload[i + 8:i + 10])[0]
                            conn_refs[conn][(payload[i + 7], ref)] += 1
                    i += 6 + length
                if len(seen) > 2_000_000:
                    seen.clear()

    import datetime as dt
    fmt = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"unique Modbus/TCP packets: {pkts}")
    if first:
        print(f"time span: {fmt(first)} .. {fmt(last)} ({(last - first) / 60:.1f} min)")
    print("requests per client -> server:", dict(clients))
    print("ADUs by direction, src, dst, function code:")
    for (d, s, t, c), n in sorted(fc.items()):
        print(f"  {d:8s} {s:>15s} -> {t:<15s} FC{c:02d} (0x{c:02X}): {n}")
    print("requests per client TCP connection (src ip:port), with first/last time and start addresses:")
    for conn, cnt in sorted(per_conn.items(), key=lambda kv: conn_span[kv[0]][0]):
        s0, s1 = conn_span[conn]
        codes = ", ".join(f"FC{c:02d}={n}" for c, n in sorted(cnt.items()))
        refs = sorted(conn_refs[conn])
        print(f"  {conn[0]}:{conn[1]:<6d} {fmt(s0)[11:19]}-{fmt(s1)[11:19]}  {codes}")
        print(f"      (fc, start addr): {refs[:12]}{' ...' if len(refs) > 12 else ''}")
    to_plc = {c for (d, s, t, c) in fc if d == "request" and t == a.plc}
    print(f"function codes sent to {a.plc}: {sorted(to_plc)}")
    writes = to_plc & {5, 6, 15, 16, 22, 23}
    print("WRITE codes present!" if writes else "no write function codes (05/06/15/16/22/23) sent")


if __name__ == "__main__":
    sys.exit(main())
