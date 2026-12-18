"""Receive controller state from the sender and drive a virtual Xbox 360 pad.

  python receiver\\receiver.py             # real virtual pad (vgamepad + ViGEmBus)
  python receiver\\receiver.py --dry-run   # just print what arrives; works on any OS
  python receiver\\receiver.py --test-rumble   # send a vibration pattern to the sender

Run it inside the RDP session. If no valid packet arrives for timeout_ms
(default 250), every button, trigger and stick is released.

With rumble on (the default), vibration that a game sets on the virtual pad is sent
back to the sender, which plays it on the real controller. --test-rumble sends a fixed
pattern instead (large motor, pause, small motor, pause), to test the path without a game.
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
from shared.protocol import (BUTTONS, NEUTRAL, RUMBLE_OFF, PadState, RumbleRepeater, Validator,  # noqa: E402
                             encode_rumble, key_from_config, new_session_id)

class DryRunSink:
    name = "dry run (printing only)"

    def __init__(self):
        self.last_print = 0.0

    motors = RUMBLE_OFF
    notifications = 0

    def enable_rumble(self, wake):
        pass  # no virtual pad, so no game can set vibration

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
        self.motors = RUMBLE_OFF  # set by ViGEm's thread, read by the main loop
        self.notifications = 0    # how many times the game set vibration (for --show)
        self._wake = None

    def enable_rumble(self, wake):
        """Track the vibration games set on the pad; call wake() on each change."""
        self._wake = wake
        self.pad.register_notification(callback_function=self._on_notification)

    def _on_notification(self, client, target, large_motor, small_motor, led_number, user_data):
        # Runs on ViGEm's thread: store the state and wake the main loop, nothing more.
        self.motors = (large_motor, small_motor)
        self.notifications += 1
        self._wake()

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
        if self._wake is not None:
            try:
                self.pad.unregister_notification()
            except Exception:
                pass
        self.pad.reset()
        self.pad.update()


class TestRumble:
    """--test-rumble: large motor 0.5 s, off 0.5 s, small motor 0.5 s, off 0.5 s, repeating."""

    PATTERN = ((200, 0), RUMBLE_OFF, (0, 200), RUMBLE_OFF)

    def __init__(self):
        self.t0 = time.monotonic()

    @property
    def motors(self):
        return self.PATTERN[int((time.monotonic() - self.t0) * 2) % 4]


def _interrupt(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="path to config.json (default: repository root)")
    ap.add_argument("--log", help="append output to this file instead of the console")
    ap.add_argument("--dry-run", action="store_true", help="print received states instead of driving a pad")
    ap.add_argument("--show", action="store_true",
                    help="log each vibration change and, every 5 s, rumble and packet counts")
    ap.add_argument("--test-rumble", action="store_true",
                    help="send a fixed vibration pattern to the sender instead of the game's")
    a = ap.parse_args()
    setup_output(a.log)

    signal.signal(signal.SIGTERM, _interrupt)
    cfg = config_mod.load(a.config)
    key = key_from_config(cfg.key)
    validator = Validator(key, max_skew=cfg.max_clock_skew_s,
                          takeover=cfg.timeout_ms / 1000, idle_reset=max(2.0, 2 * cfg.timeout_ms / 1000))
    timeout = cfg.timeout_ms / 1000.0
    sink = DryRunSink() if a.dry_run else VGamepadSink()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((cfg.bind, cfg.port))
    sock.setblocking(False)
    log("Listening on UDP %s:%d -> %s. Ctrl+C to stop." % (cfg.bind, cfg.port, sink.name))

    # Rumble goes back to whoever sent the last accepted packet, from this same socket.
    rumble_on = cfg.rumble or a.test_rumble
    rumble_src = TestRumble() if a.test_rumble else sink
    repeater = RumbleRepeater()
    origin = new_session_id()
    rumble_seq = 0
    peer = None
    shown_motors = RUMBLE_OFF
    show_rumble = a.dry_run or a.test_rumble or a.show
    last_rumble_line = 0.0
    rumble_sent = 0
    rumble_errors = []
    rumble_unsent = 0   # loop passes where vibration was on but no sender was active
    notified_t = 0
    # ViGEm's callback wakes the select() below through this pair, so vibration is sent at once.
    wake_r, wake_w = socket.socketpair()
    wake_r.setblocking(False)
    wake_w.setblocking(False)

    def wake():
        try:
            wake_w.send(b"\0")
        except OSError:
            pass  # buffer full: a wake-up is already pending

    if cfg.rumble and not a.test_rumble:
        sink.enable_rumble(wake)
    if rumble_on:
        log("Rumble: %s, sent back to the sender." % ("test pattern" if a.test_rumble else "from games"))

    applied = NEUTRAL
    active = False
    last_rx = 0.0
    accepted = 0
    drops = collections.Counter()
    stats_t = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            if active:
                wait = last_rx + timeout - now
                if rumble_on:
                    due = repeater.next_due()
                    if due is not None:
                        wait = min(wait, due - now)
                    if a.test_rumble:
                        wait = min(wait, 0.05)  # the pattern changes without a wake-up
                wait = max(0.0, wait)
            else:
                wait = 1.0
            readable, _, _ = select.select([sock, wake_r], [], [], wait)
            if wake_r in readable:
                try:
                    while wake_r.recv(64):
                        pass
                except OSError:
                    pass
            newest = None
            if sock in readable:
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
                        repeater.reset()  # a new sender knows nothing yet: send the current state
                    peer = addr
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
                repeater.reset()  # send the current state again when packets resume
                log("No packets for %d ms: released all inputs." % cfg.timeout_ms)
            if rumble_on and active and peer is not None:
                motors = rumble_src.motors
                if repeater.due(motors, now):
                    rumble_seq += 1
                    try:
                        sock.sendto(encode_rumble(key, validator.session, origin, rumble_seq, *motors), peer)
                        rumble_sent += 1
                    except OSError as e:
                        rumble_errors.append(str(e))  # the next repeat or change tries again
                    # at most 10 lines/s, but always show "off" so the end of each effect is visible
                    if show_rumble and motors != shown_motors and (
                            motors == RUMBLE_OFF or now - last_rumble_line >= 0.1):
                        log("  rumble large=%d small=%d" % motors)
                        shown_motors = motors
                        last_rumble_line = now
            elif rumble_on and rumble_src.motors != RUMBLE_OFF:
                rumble_unsent += 1
            if now - stats_t >= 5.0:
                if a.show and rumble_on:
                    line = "Last %.0f s: %d input packets, rumble: %d changes from the game, %d sent" % (
                        now - stats_t, accepted, sink.notifications - notified_t, rumble_sent)
                    if rumble_errors:
                        line += ", %d send errors (last: %s)" % (len(rumble_errors), rumble_errors[-1])
                    if rumble_unsent:
                        line += ", vibration on while no sender was active"
                    log(line + ", now large=%d small=%d" % rumble_src.motors)
                notified_t = sink.notifications
                rumble_sent = 0
                rumble_errors = []
                rumble_unsent = 0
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
        wake_r.close()
        wake_w.close()
        log("Stopped; inputs released.")


if __name__ == "__main__":
    main()
