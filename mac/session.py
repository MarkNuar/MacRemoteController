"""Mac-side helpers: is a Remote Desktop session open, and keeping the Mac awake while playing."""
from __future__ import annotations

import ctypes
import ctypes.util
import socket
import subprocess
import threading
from typing import Optional

RDP_CHECK_INTERVAL = 2.0   # seconds between Remote Desktop checks
ACTIVITY_INTERVAL = 30.0   # at most one "user is active" declaration this often


def rdp_connected(netstat_output: str, ip: str, port: int) -> bool:
    """True if `netstat -an -p tcp` output shows an ESTABLISHED connection to ip:port."""
    target = "%s.%d" % (ip, port)  # macOS netstat writes address.port
    for line in netstat_output.splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[0].startswith("tcp") and parts[4] == target and parts[5] == "ESTABLISHED":
            return True
    return False


class RdpWatcher:
    """Checks in a background thread whether a Remote Desktop connection to host:port is open.

    The check runs `netstat` (a few milliseconds) every RDP_CHECK_INTERVAL seconds,
    off the controller loop, so it never delays input.
    """

    def __init__(self, host: str, port: int, log):
        self.host = host
        self.port = port
        self.log = log
        self.active = False
        self._resolve_error = ""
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
            out = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True,
                                 timeout=5).stdout
        except (OSError, subprocess.SubprocessError) as e:
            self.log("netstat failed: %s" % e)
            return  # keep the previous answer
        self.active = rdp_connected(out, ip, self.port)

    def _run(self):
        while not self._stop.wait(RDP_CHECK_INTERVAL):
            self.check_once()


class UserActivity:
    """Tells macOS the user is active, like a key press would, so the Mac does not sleep
    while only the controller is used. Rate-limited; does nothing on other systems."""

    def __init__(self):
        self.last = float("-inf")
        self.proc = None

    def declare(self, now: float):
        if now - self.last < ACTIVITY_INTERVAL:
            return
        self.last = now
        if self.proc is not None and self.proc.poll() is None:
            return  # previous one still running
        try:
            # -u: declare user activity (resets the idle timer); -t 1: release after 1 s
            self.proc = subprocess.Popen(["caffeinate", "-u", "-t", "1"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.proc = None


def hide_from_dock() -> bool:
    """Turn this process into a background helper app: no Dock icon, no menu bar.

    SDL's video setup (needed to read the controller) registers Python as a regular app,
    which puts it in the Dock. Calls [NSApp setActivationPolicy:Accessory] through the
    Objective-C runtime, so no extra package is needed. Returns False if it failed.
    """
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        get_app = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        set_policy = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(
            ("objc_msgSend", objc))
        app = get_app(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
        if not app:
            return False
        return bool(set_policy(app, objc.sel_registerName(b"setActivationPolicy:"), 1))  # 1 = Accessory
    except (OSError, AttributeError, TypeError):
        return False
