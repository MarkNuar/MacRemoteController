"""Receive controller state from the sender and drive a virtual Xbox 360 pad.

  python receiver\\receiver.py             # real virtual pad (vgamepad + ViGEmBus)
  python receiver\\receiver.py --dry-run   # just print what arrives; works on any OS

Run it inside the RDP session. If no valid packet arrives for timeout_ms
(default 250), every button, trigger and stick is released.
"""
from __future__ import annotations

import argparse
import collections
import os
import select
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared import config as config_mod  # noqa: E402
from shared.console import log, setup as setup_output  # noqa: E402
from shared.protocol import BUTTONS, NEUTRAL, PadState, Validator, key_from_config  # noqa: E402

class DryRunSink:
    name = "dry run (printing only)"

    def __init__(self):
        self.last_print = 0.0

    def apply(self, state: PadState):
        now = time.monotonic()
        if state == NEUTRAL or now - self.last_print >= 0.1:
            log("  " + state.describe())
            self.last_print = now

    def close(self):
        pass


class VGamepadSink:
    name = "virtual Xbox 360 pad (vgamepad)"

    def __init__(self):
        try:
            import vgamepad as vg
        except ImportError:
            raise SystemExit("vgamepad is not installed: pip install -r receiver\\requirements.txt")
        for name, bit in BUTTONS.items():
            if vg.XUSB_BUTTON["XUSB_GAMEPAD_" + name] != bit:
                raise SystemExit("vgamepad button value mismatch for %s" % name)
        try:
            self.pad = vg.VX360Gamepad()
        except Exception as e:
            raise SystemExit("Could not create the virtual pad (is ViGEmBus installed?): %r" % e)
        self.buttons = [(bit, vg.XUSB_BUTTON(bit)) for bit in BUTTONS.values()]

    def apply(self, state: PadState):
        p = self.pad
        for bit, button in self.buttons:
            if state.buttons & bit:
                p.press_button(button=button)
            else:
                p.release_button(button=button)
        p.left_trigger(value=state.lt)
        p.right_trigger(value=state.rt)
        p.left_joystick(x_value=state.lx, y_value=state.ly)
        p.right_joystick(x_value=state.rx, y_value=state.ry)
        p.update()

    def close(self):
        self.pad.reset()
        self.pad.update()


def _interrupt(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="path to config.json (default: repository root)")
    ap.add_argument("--log", help="append output to this file instead of the console")
    ap.add_argument("--dry-run", action="store_true", help="print received states instead of driving a pad")
    a = ap.parse_args()
    setup_output(a.log)

    signal.signal(signal.SIGTERM, _interrupt)
    cfg = config_mod.load(a.config)
    validator = Validator(key_from_config(cfg.key), max_skew=cfg.max_clock_skew_s,
                          takeover=cfg.timeout_ms / 1000, idle_reset=max(2.0, 2 * cfg.timeout_ms / 1000))
    timeout = cfg.timeout_ms / 1000.0
    sink = DryRunSink() if a.dry_run else VGamepadSink()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((cfg.bind, cfg.port))
    sock.setblocking(False)
    log("Listening on UDP %s:%d -> %s. Ctrl+C to stop." % (cfg.bind, cfg.port, sink.name))

    applied = NEUTRAL
    active = False
    last_rx = 0.0
    accepted = 0
    drops = collections.Counter()
    stats_t = time.monotonic()
    try:
        while True:
            wait = max(0.0, last_rx + timeout - time.monotonic()) if active else 1.0
            readable, _, _ = select.select([sock], [], [], wait)
            newest = None
            if readable:
                while True:  # drain everything queued, keep the newest valid state
                    try:
                        data, addr = sock.recvfrom(2048)
                    except (BlockingIOError, InterruptedError):
                        break
                    except OSError:
                        continue  # e.g. WSAECONNRESET on Windows; ignore
                    pkt, result = validator.check(data)
                    if pkt is None:
                        drops[result] += 1
                        continue
                    accepted += 1
                    if result == "new session":
                        log("Sender session %016x from %s:%d" % (pkt.session, addr[0], addr[1]))
                    newest = pkt.state
            now = time.monotonic()
            if newest is not None:
                last_rx = now
                if not active:
                    log("Receiving.")
                    active = True
                if newest != applied:
                    sink.apply(newest)
                    applied = newest
            elif active and now - last_rx >= timeout:
                if applied != NEUTRAL:
                    sink.apply(NEUTRAL)
                    applied = NEUTRAL
                active = False
                log("No packets for %d ms: released all inputs." % cfg.timeout_ms)
            if now - stats_t >= 5.0:
                if drops:
                    log("Last %.0f s: %d accepted, dropped %s" % (
                        now - stats_t, accepted, ", ".join("%d %s" % (n, r) for r, n in drops.items())))
                drops.clear()
                accepted = 0
                stats_t = now
    except KeyboardInterrupt:
        pass
    finally:
        sink.close()
        log("Stopped; inputs released.")


if __name__ == "__main__":
    main()
