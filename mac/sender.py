#!/usr/bin/env python3
"""Read a game controller on the Mac and send its state to the Windows receiver.

  python3 mac/sender.py            # real controller (pygame-ce)
  python3 mac/sender.py --fake     # synthetic input, no controller or pygame needed
  python3 mac/sender.py --show     # also print the state as it changes

The controller is polled at rate_hz (default 120). A packet goes out on the next
poll after any change, and at keepalive_hz (default 20) while nothing changes.

To save power, polling slows down when there is nothing to do:
  * controller untouched for idle_after_s (default 10): poll at idle_rate_hz (default 40),
    back to rate_hz as soon as anything changes;
  * no controller connected: check for one twice a second and send nothing
    (the receiver then releases all inputs).
"""
from __future__ import annotations

import argparse
import math
import os
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared import config as config_mod  # noqa: E402
from shared.console import log, setup as setup_output  # noqa: E402
from shared.protocol import BUTTONS, NEUTRAL, PadState, encode, key_from_config, new_session_id  # noqa: E402

NO_CONTROLLER_INTERVAL = 0.5  # seconds between polls while no controller is connected


class FakeSource:
    """Moving pattern: left stick circles, A blinks, RT ramps, D-pad cycles."""

    name = "fake input"
    connected = True

    def __init__(self):
        self.t0 = time.monotonic()

    def read(self) -> PadState:
        t = time.monotonic() - self.t0
        dpad = ("DPAD_UP", "DPAD_RIGHT", "DPAD_DOWN", "DPAD_LEFT")[int(t) % 4]
        buttons = BUTTONS[dpad] | (BUTTONS["A"] if int(t * 2) % 2 else 0)
        return PadState(
            buttons=buttons,
            lt=0,
            rt=int((t % 2.0) / 2.0 * 255),
            lx=int(math.cos(t * math.pi) * 32767),
            ly=int(math.sin(t * math.pi) * 32767),
        )

    def close(self):
        pass


class PygameSource:
    """First connected game controller, via SDL's GameController mapping."""

    def __init__(self):
        # Must be set before SDL starts: keep receiving input while another app
        # (Windows App) has focus, and do not show a Dock icon.
        os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
        os.environ["SDL_MAC_BACKGROUND_APP"] = "1"
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        try:
            import pygame
            from pygame._sdl2 import controller
        except ImportError:
            raise SystemExit("pygame-ce is not installed: pip3 install -r mac/requirements.txt")
        self.pg = pygame
        self.ctl = controller
        pygame.display.init()  # needed to pump events; no window is opened
        controller.init()
        self.pad = None
        self.name = "no controller"
        self.next_scan = 0.0
        self.waiting_logged = False
        P = pygame
        self.button_map = [
            (P.CONTROLLER_BUTTON_A, BUTTONS["A"]),
            (P.CONTROLLER_BUTTON_B, BUTTONS["B"]),
            (P.CONTROLLER_BUTTON_X, BUTTONS["X"]),
            (P.CONTROLLER_BUTTON_Y, BUTTONS["Y"]),
            (P.CONTROLLER_BUTTON_BACK, BUTTONS["BACK"]),
            (P.CONTROLLER_BUTTON_GUIDE, BUTTONS["GUIDE"]),
            (P.CONTROLLER_BUTTON_START, BUTTONS["START"]),
            (P.CONTROLLER_BUTTON_LEFTSTICK, BUTTONS["LEFT_THUMB"]),
            (P.CONTROLLER_BUTTON_RIGHTSTICK, BUTTONS["RIGHT_THUMB"]),
            (P.CONTROLLER_BUTTON_LEFTSHOULDER, BUTTONS["LEFT_SHOULDER"]),
            (P.CONTROLLER_BUTTON_RIGHTSHOULDER, BUTTONS["RIGHT_SHOULDER"]),
            (P.CONTROLLER_BUTTON_DPAD_UP, BUTTONS["DPAD_UP"]),
            (P.CONTROLLER_BUTTON_DPAD_DOWN, BUTTONS["DPAD_DOWN"]),
            (P.CONTROLLER_BUTTON_DPAD_LEFT, BUTTONS["DPAD_LEFT"]),
            (P.CONTROLLER_BUTTON_DPAD_RIGHT, BUTTONS["DPAD_RIGHT"]),
        ]

    def _ensure_pad(self):
        if self.pad is not None:
            if self.pad.attached():
                return
            log("Controller disconnected: %s (released inputs; not sending until one connects)" % self.name)
            self.pad = None
            self.name = "no controller"
        now = time.monotonic()
        if now < self.next_scan:
            return
        self.next_scan = now + 1.0
        for i in range(self.ctl.get_count()):
            if self.ctl.is_controller(i):
                self.pad = self.ctl.Controller(i)
                self.name = self.pad.name
                log("Controller connected: %s" % self.name)
                self.waiting_logged = False
                return
        if not self.waiting_logged:
            log("Waiting for a controller (not sending meanwhile).")
            self.waiting_logged = True

    @property
    def connected(self) -> bool:
        return self.pad is not None

    def read(self) -> PadState:
        self.pg.event.get()  # pump SDL so device state and hot-plug are updated
        self._ensure_pad()
        pad = self.pad
        if pad is None:
            return NEUTRAL
        P = self.pg
        buttons = 0
        for sdl_button, bit in self.button_map:
            if pad.get_button(sdl_button):
                buttons |= bit
        # SDL: sticks -32768..32767 with +y down, triggers 0..32767.
        # XInput: +y up, triggers 0..255.
        return PadState(
            buttons=buttons,
            lt=pad.get_axis(P.CONTROLLER_AXIS_TRIGGERLEFT) * 255 // 32767,
            rt=pad.get_axis(P.CONTROLLER_AXIS_TRIGGERRIGHT) * 255 // 32767,
            lx=pad.get_axis(P.CONTROLLER_AXIS_LEFTX),
            ly=-pad.get_axis(P.CONTROLLER_AXIS_LEFTY),
            rx=pad.get_axis(P.CONTROLLER_AXIS_RIGHTX),
            ry=-pad.get_axis(P.CONTROLLER_AXIS_RIGHTY),
        ).clamped()

    def close(self):
        self.pg.quit()


def _interrupt(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="path to config.json (default: repository root)")
    ap.add_argument("--log", help="append output to this file instead of the console")
    ap.add_argument("--fake", action="store_true", help="send synthetic input instead of reading a controller")
    ap.add_argument("--show", action="store_true", help="print the state when it changes (at most 10 lines/s)")
    ap.add_argument("--host", help="override the receiver host from the config")
    a = ap.parse_args()
    setup_output(a.log)

    signal.signal(signal.SIGTERM, _interrupt)
    cfg = config_mod.load(a.config)
    key = key_from_config(cfg.key)
    host = a.host or cfg.host
    if not host:
        raise SystemExit("No receiver host: set 'host' in config.json or pass --host.")
    active_interval = 1.0 / cfg.rate_hz
    idle_interval = 1.0 / min(cfg.idle_rate_hz, cfg.rate_hz)
    keepalive = 1.0 / cfg.keepalive_hz
    if keepalive * 1000 >= cfg.timeout_ms / 2:
        log("Warning: keepalive_hz=%g leaves fewer than 2 packets per %d ms timeout window."
              % (cfg.keepalive_hz, cfg.timeout_ms))

    source = FakeSource() if a.fake else PygameSource()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    session = new_session_id()
    seq = 0
    log("Sending to %s:%d, polling at %g Hz (%g Hz after %g s idle), keepalive %g Hz, source: %s. Ctrl+C to stop."
        % (host, cfg.port, cfg.rate_hz, cfg.idle_rate_hz, cfg.idle_after_s, cfg.keepalive_hz, source.name))

    def send(state):
        nonlocal seq
        seq += 1
        sock.sendto(encode(key, session, seq, state), (host, cfg.port))

    last_error = ""

    def try_send(state):
        nonlocal last_error
        try:
            send(state)
            if last_error:
                log("Sending again.")
                last_error = ""
            return True
        except OSError as e:  # e.g. VPN down; keep trying
            if str(e) != last_error:
                log("Send failed: %s (will keep retrying)" % e)
                last_error = str(e)
            return False

    last_state = None          # None: nothing sent yet, or the controller went away
    last_send = float("-inf")
    last_change = time.monotonic()
    last_show = 0.0
    sent = 0
    stats_t = time.monotonic()
    next_t = time.monotonic()
    interval = active_interval
    try:
        while True:
            state = source.read()
            now = time.monotonic()
            if source.connected:
                changed = state != last_state
                if changed:
                    last_change = now
                # half an interval of slack, so keepalives land on a poll instead of one late
                if changed or now - last_send >= keepalive - interval / 2:
                    try_send(state)
                    sent += 1
                    last_send = now
                    if a.show and changed and now - last_show >= 0.1:
                        log(state.describe())
                        last_show = now
                last_state = state
                interval = idle_interval if now - last_change >= cfg.idle_after_s else active_interval
            else:
                if last_state is not None:  # controller just went away: release on the PC now
                    for _ in range(3):
                        try_send(NEUTRAL)
                    last_state = None
                interval = NO_CONTROLLER_INTERVAL
            if a.show and now - stats_t >= 5.0:
                log("(%.0f packets/s, polling at %.0f Hz)" % (sent / (now - stats_t), 1 / interval))
                sent, stats_t = 0, now
            next_t += interval
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -interval:
                next_t = time.monotonic()  # fell behind (e.g. laptop slept): don't burst
    except KeyboardInterrupt:
        pass
    finally:
        # Tell the receiver to let go now rather than after its timeout.
        for _ in range(3):
            try:
                send(NEUTRAL)
            except OSError:
                pass
        source.close()
        log("Stopped; sent neutral state.")


if __name__ == "__main__":
    main()
