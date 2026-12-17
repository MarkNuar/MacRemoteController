"""Sender helpers shared by every OS: is a Remote Desktop session open, and declaring
user activity while playing. The OS-specific parts live in platform_mac / platform_win."""
from __future__ import annotations

import socket
import sys
import threading
from typing import Callable, Optional

RDP_CHECK_INTERVAL = 2.0   # seconds between Remote Desktop checks
ACTIVITY_INTERVAL = 30.0   # at most one "user is active" declaration this often


def platform():
    """The module with this OS's parts, or None where the sender has none (e.g. Linux)."""
    if sys.platform == "darwin":
        from sender import platform_mac
        return platform_mac
    if sys.platform == "win32":
        from sender import platform_win
        return platform_win
    return None


class RdpWatcher:
    """Checks in a background thread whether a Remote Desktop connection to host:port is open.

    The check (a few milliseconds) runs every RDP_CHECK_INTERVAL seconds, off the
    controller loop, so it never delays input. `check(ip, port)` returns whether an
    ESTABLISHED TCP connection exists and raises OSError if it cannot tell.
    """

    def __init__(self, host: str, port: int, log, check: Callable[[str, int], bool]):
        self.host = host
        self.port = port
        self.log = log
        self.check = check
        self.active = False
        self._resolve_error = ""
        self._check_error = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="rdp-watcher", daemon=True)

    def start(self):
        self.check_once()  # know the answer before the first loop iteration
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _resolve(self) -> Optional[str]:
        try:
            ip = socket.gethostbyname(self.host)
            self._resolve_error = ""
            return ip
        except OSError as e:
            if str(e) != self._resolve_error:
                self.log("Cannot resolve %s (%s); treating as no Remote Desktop session." % (self.host, e))
                self._resolve_error = str(e)
            return None

    def check_once(self):
        ip = self._resolve()
        if ip is None:
            self.active = False
            return
        try:
            self.active = self.check(ip, self.port)
            self._check_error = ""
        except OSError as e:
            if str(e) != self._check_error:
                self.log("Remote Desktop check failed: %s" % e)
                self._check_error = str(e)
            # keep the previous answer

    def _run(self):
        while not self._stop.wait(RDP_CHECK_INTERVAL):
            self.check_once()


class UserActivity:
    """Declares user activity, like a key press would, so the computer does not sleep or
    lock while only the controller is used. Rate-limited; `backend` is the platform's
    Activity object (None: do nothing)."""

    def __init__(self, backend):
        self.backend = backend
        self.last = float("-inf")

    def declare(self, now: float):
        if self.backend is None or now - self.last < ACTIVITY_INTERVAL:
            return
        self.last = now
        self.backend.declare()
