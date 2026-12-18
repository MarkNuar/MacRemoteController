#!/usr/bin/env python3
"""Read a game controller on this computer (macOS or Windows) and send its state to the
receiver on the Windows PC.

  python3 sender/sender.py            # real controller (pygame-ce)
  python3 sender/sender.py --fake     # synthetic input, no controller or pygame needed
  python3 sender/sender.py --show     # also print the state as it changes
  python3 sender/sender.py --always   # forward even without a Remote Desktop session

With require_rdp (the default), the sender sleeps until a Remote Desktop client
(Windows App, Remote Desktop Connection) has a connection to the PC open: it checks
every 2 s, does not touch the controller and sends nothing meanwhile. --fake and
--always skip this check. On Windows, run it with `py` or `python` instead of python3.

The controller is polled at rate_hz (default 120). A packet goes out on the next
poll after any change, and at keepalive_hz (default 20) while nothing changes.

To save power, polling slows down when there is nothing to do:
  * controller untouched for idle_after_s (default 10): poll at idle_rate_hz (default 40),
    back to rate_hz as soon as anything changes;
  * no controller connected: check for one twice a second and send nothing
    (the receiver then releases all inputs).

The sender never keeps the computer awake by itself. While you use the controller, it
tells the system you are active (like a key press, at most every 30 s), so the computer
sleeps and locks on its normal timer once you stop playing.

With rumble on (the default), vibration from the PC arrives on the same socket and is
played on the controller. Each update runs for 250 ms unless the next one renews it,
so the controller goes quiet by itself if the PC stops sending.
"""
from __future__ import annotations

import argparse
import collections
import math
import os
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared import config as config_mod  # noqa: E402
from shared.console import log, setup as setup_output  # noqa: E402
from shared.protocol import (BUTTONS, NEUTRAL, RUMBLE_HOLD_MS, RUMBLE_OFF, PadState,  # noqa: E402
                             RumbleValidator, encode, key_from_config, new_session_id)
from sender.session import RDP_CHECK_INTERVAL, RdpWatcher, UserActivity, platform  # noqa: E402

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

    def rumble(self, large: int, small: int):
        pass  # no motors; --show prints what arrives

    def close(self):
        pass


class PygameSource:
    """First connected game controller, via SDL's GameController mapping."""

    def __init__(self):
        # Must be set before SDL starts: keep receiving input while another app
        # (the Remote Desktop client) has focus.
        os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
        # SDL otherwise blocks display sleep for as long as it runs (it assumes a game window).
        os.environ["SDL_VIDEO_ALLOW_SCREENSAVER"] = "1"
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        try:
            import pygame
            from pygame._sdl2 import controller
        except ImportError:
            raise SystemExit("pygame-ce is not installed: python3 -m pip install -r sender/requirements.txt")
        self.pg = pygame
        self.ctl = controller
        pygame.display.init()  # needed to pump events; no window is opened
        plat = platform()
        if plat is not None:
            plat.after_display_init(log)
        controller.init()
        self.pad = None
        self.name = "no controller"
        self.next_scan = 0.0
        self.waiting_logged = False
        self.can_rumble = True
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
                self.can_rumble = True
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

    def rumble(self, large: int, small: int):
        """Run the motors (0..255 each) for RUMBLE_HOLD_MS; both 0 stops them."""
        pad = self.pad
        if pad is None or not self.can_rumble:
            return
        try:
            if not (large or small):
                pad.stop_rumble()
            elif not pad.rumble(large / 255.0, small / 255.0, RUMBLE_HOLD_MS):
                raise self.pg.error("SDL refused the request")
        except (AttributeError, self.pg.error) as e:  # old pygame-ce, or no rumble support
            log("Rumble not available on %s (%s); ignoring vibration." % (self.name, e))
            self.can_rumble = False

    def close(self):
        if self.pad is not None:
            self.rumble(*RUMBLE_OFF)
        self.pg.quit()


class RumbleIn:
    """Reads rumble packets from the PC on the sender's socket (non-blocking)."""

    def __init__(self, sock, key: bytes, session: int):
        self.sock = sock
        self.validator = RumbleValidator(key, session)
        self.drops = collections.Counter()
        self.received = 0
        self.working_logged = False

    def poll(self):
        """Return the newest valid (large, small) waiting on the socket, or None."""
        newest = None
        for _ in range(256):  # bounded: never stall the poll loop
            try:
                data, _ = self.sock.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                continue  # e.g. WSAECONNRESET on Windows after an ICMP "port unreachable"
            pkt, result = self.validator.check(data)
            if pkt is None:
                self.drops[result] += 1
                continue
            self.received += 1
            newest = (pkt.large, pkt.small)
            if not self.working_logged:
                log("Rumble: receiving vibration updates from the PC.")
                self.working_logged = True
        return newest


def _interrupt(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="path to config.json (default: repository root)")
    ap.add_argument("--log", help="append output to this file instead of the console")
    ap.add_argument("--fake", action="store_true", help="send synthetic input instead of reading a controller")
    ap.add_argument("--show", action="store_true", help="print the state when it changes (at most 10 lines/s)")
    ap.add_argument("--host", help="override the receiver host from the config")
    ap.add_argument("--always", action="store_true",
                    help="forward even without a Remote Desktop session (ignores require_rdp)")
    a = ap.parse_args()
    setup_output(a.log)

    signal.signal(signal.SIGTERM, _interrupt)
    if hasattr(signal, "SIGBREAK"):  # Windows: Ctrl+Break, console closed
        signal.signal(signal.SIGBREAK, _interrupt)
    plat = platform()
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

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("", 0))  # bound now so rumble can be read before the first send (Windows needs it)
    sock.setblocking(False)
    session = new_session_id()
    seq = 0
    rumble_in = RumbleIn(sock, key, session) if cfg.rumble else None
    motors = RUMBLE_OFF
    watcher = None
    if cfg.require_rdp and not (a.fake or a.always):
        if plat is None:
            raise SystemExit("The Remote Desktop check supports macOS and Windows only: "
                             "pass --always or set require_rdp to false.")
        watcher = RdpWatcher(cfg.rdp_host or host, cfg.rdp_port, log, plat.connection_open)
        watcher.start()
    activity = None if a.fake or plat is None else UserActivity(plat.Activity())
    log("Sending to %s:%d, polling at %g Hz (%g Hz after %g s idle), keepalive %g Hz. Ctrl+C to stop."
        % (host, cfg.port, cfg.rate_hz, cfg.idle_rate_hz, cfg.idle_after_s, cfg.keepalive_hz))
    if watcher is not None:
        log("Forwarding only while a Remote Desktop session to %s:%d is open." % (watcher.host, watcher.port))
        if not watcher.active:
            log("No Remote Desktop session: sleeping until one starts.")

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

    def release():
        """Let go of everything on the PC now, rather than after its timeout; stop vibrating."""
        nonlocal motors
        for _ in range(3):
            try_send(NEUTRAL)
        if source is not None and motors != RUMBLE_OFF:
            source.rumble(*RUMBLE_OFF)
        motors = RUMBLE_OFF

    source = None              # opened only while forwarding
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
            now = time.monotonic()
            if watcher is not None and not watcher.active:
                if source is not None:  # the session just ended
                    if last_state is not None:
                        release()
                        last_state = None
                    source.close()
                    source = None
                    log("Remote Desktop session ended: sleeping until the next one.")
                    if os.name == "posix":
                        # Start afresh: pygame cannot be unloaded, and a new process sleeps in
                        # ~16 MB instead of ~83 MB. Same process id, so Ctrl+C and launchd still work.
                        # Not on Windows: there execv starts a new process, which Task Scheduler
                        # would lose track of; pygame stays loaded instead (memory only).
                        watcher.stop()
                        os.execv(sys.executable, [sys.executable] + sys.argv)
                interval = RDP_CHECK_INTERVAL / 4  # notice a new session within ~0.5 s of the check
            else:
                if source is None:
                    if watcher is not None:
                        log("Remote Desktop session open: forwarding the controller.")
                    source = FakeSource() if a.fake else PygameSource()
                    if a.fake:
                        log("Source: fake input")
                state = source.read()
                now = time.monotonic()
                if rumble_in is not None:
                    new_motors = rumble_in.poll()
                    if new_motors is not None and source.connected:
                        # Apply every update, even an unchanged one: each renews the 250 ms hold.
                        if new_motors != RUMBLE_OFF or motors != RUMBLE_OFF:
                            source.rumble(*new_motors)
                        if a.show and new_motors != motors:
                            log("rumble large=%d small=%d" % new_motors)
                        motors = new_motors
                if source.connected:
                    changed = state != last_state
                    if changed:
                        last_change = now
                        if activity is not None:
                            activity.declare(now)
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
                        release()
                        last_state = None
                    interval = NO_CONTROLLER_INTERVAL
            if a.show and now - stats_t >= 5.0:
                extra = ""
                if rumble_in is not None and (rumble_in.received or rumble_in.drops):
                    extra = ", rumble: %d received" % rumble_in.received
                    if rumble_in.drops:
                        extra += ", dropped " + ", ".join("%d %s" % (n, r) for r, n in rumble_in.drops.items())
                    rumble_in.received = 0
                    rumble_in.drops.clear()
                log("(%.0f packets/s, polling at %.1f Hz%s)" % (sent / (now - stats_t), 1 / interval, extra))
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
        if watcher is not None:
            watcher.stop()
        if source is not None:
            release()
            source.close()
        log("Stopped." + (" Sent neutral state." if source is not None else ""))

if __name__ == "__main__":
    main()
