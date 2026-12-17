#!/usr/bin/env python3
"""UDP reachability probe: does UDP traffic reach the office PC over the VPN?

Standard library only. Run the listener on the receiver PC, then the sender on the sender machine.

  Windows:  python udp_probe.py listen [--port 45000]
  Sender:   python3 udp_probe.py send <pc-ip> [--port 45000] [--seconds 10] [--rate 120]

The sender sends numbered packets at the gamepad rate (120 Hz by default).
The listener counts them, reports loss and reordering, and echoes each one back.
The echo is only extra information: the forwarder needs sender -> PC traffic only,
so a working forward path with no echoes is still a pass.

If nothing arrives, first allow inbound UDP on the port in Windows Defender Firewall
(run in an admin PowerShell on the PC):
  New-NetFirewallRule -DisplayName "gamepad-probe" -Direction Inbound -Protocol UDP -LocalPort 45000 -Action Allow
"""
import argparse
import functools
import select
import socket
import struct
import time

MAGIC = b"GPRB"
FMT = "!4sIdI"  # magic, seq, send time, total packets planned
SIZE = struct.calcsize(FMT)
PAD = 64  # make the packet roughly the size of a real gamepad packet

print = functools.partial(print, flush=True)  # show output at once, even when piped to a file


def listen(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(1.0)
    print("Listening on UDP 0.0.0.0:%d (Ctrl+C to stop)" % port)
    received = 0
    reordered = 0
    highest = -1
    planned = 0
    sources = set()
    last_report = time.monotonic()
    try:
        while True:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                if received and time.monotonic() - last_report > 2.0:
                    _report(received, highest, reordered, planned, sources)
                    received, reordered, highest, planned = 0, 0, -1, 0
                    sources = set()
                    last_report = time.monotonic()
                continue
            if len(data) < SIZE or data[:4] != MAGIC:
                print("Ignored %d bytes from %s:%d (not a probe packet)" % (len(data), addr[0], addr[1]))
                continue
            _, seq, _, total = struct.unpack(FMT, data[:SIZE])
            if received == 0:
                print("First packet from %s:%d" % addr)
            if addr not in sources:
                sources.add(addr)
            received += 1
            planned = total
            if seq < highest:
                reordered += 1
            highest = max(highest, seq)
            sock.sendto(data, addr)  # echo
            last_report = time.monotonic()
    except KeyboardInterrupt:
        if received:
            _report(received, highest, reordered, planned, sources)
        print("Stopped.")


def _report(received, highest, reordered, planned, sources):
    expected = planned or (highest + 1)
    lost = max(expected - received, 0)
    pct = 100.0 * lost / expected if expected else 0.0
    print("--- burst finished ---")
    print("  from:       %s" % ", ".join("%s:%d" % s for s in sorted(sources)))
    print("  received:   %d of %d (%.1f%% lost)" % (received, expected, pct))
    print("  reordered:  %d" % reordered)
    print("RESULT: PASS - UDP reaches this PC" if received else "RESULT: FAIL")


def send(host, port, seconds, rate):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    total = int(seconds * rate)
    interval = 1.0 / rate
    rtts = []
    echoes = 0
    print("Sending %d packets to %s:%d at %d Hz..." % (total, host, port, rate))
    start = time.monotonic()
    next_t = start
    errors = 0
    for seq in range(total):
        pkt = struct.pack(FMT, MAGIC, seq, time.monotonic(), total).ljust(PAD, b"\0")
        try:
            sock.sendto(pkt, (host, port))
        except OSError as e:
            errors += 1
            if errors == 1:
                print("Send error: %s" % e)
        next_t += interval
        # wait until the next send time, reading echoes as soon as they arrive
        while True:
            echoes += _drain(sock, rtts)
            delay = next_t - time.monotonic()
            if delay <= 0:
                break
            select.select([sock], [], [], delay)
    elapsed = time.monotonic() - start
    # wait a little for late echoes
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        echoes += _drain(sock, rtts)
        time.sleep(0.01)
    print("Sent %d packets in %.1f s (%.0f Hz achieved), %d send errors" % (total, elapsed, total / elapsed, errors))
    if echoes:
        rtts.sort()
        print("Echoes back: %d of %d" % (echoes, total))
        print("Round trip (ms): min %.1f, median %.1f, p95 %.1f, max %.1f" % (
            rtts[0] * 1000, rtts[len(rtts) // 2] * 1000,
            rtts[int(len(rtts) * 0.95)] * 1000, rtts[-1] * 1000))
        print("RESULT: PASS (both directions work)")
    else:
        print("No echoes came back. Look at the listener's output on the PC:")
        print("  if it shows a 'burst finished' report, the forward path works (that is all we need);")
        print("  if it shows nothing, UDP %d is blocked (firewall on the PC, or the VPN)." % port)


def _drain(sock, rtts):
    n = 0
    while True:
        try:
            data, _ = sock.recvfrom(2048)
        except (BlockingIOError, InterruptedError):
            return n
        except OSError:
            return n  # e.g. ICMP port unreachable reported on some systems
        if len(data) >= SIZE and data[:4] == MAGIC:
            _, _, sent_at, _ = struct.unpack(FMT, data[:SIZE])
            rtts.append(time.monotonic() - sent_at)
            n += 1


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="mode", required=True)
    pl = sub.add_parser("listen", help="run on the Windows PC")
    pl.add_argument("--port", type=int, default=45000)
    ps = sub.add_parser("send", help="run on the sender machine")
    ps.add_argument("host")
    ps.add_argument("--port", type=int, default=45000)
    ps.add_argument("--seconds", type=float, default=10.0)
    ps.add_argument("--rate", type=int, default=120)
    a = p.parse_args()
    if a.mode == "listen":
        listen(a.port)
    else:
        send(a.host, a.port, a.seconds, a.rate)


if __name__ == "__main__":
    main()
