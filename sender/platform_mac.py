"""macOS parts of the sender: the Remote Desktop check, user activity and the Dock icon."""
from __future__ import annotations

import ctypes
import ctypes.util
import subprocess


def rdp_connected(netstat_output: str, ip: str, port: int) -> bool:
    """True if macOS `netstat -an -p tcp` output shows an ESTABLISHED connection to ip:port."""
    target = "%s.%d" % (ip, port)  # macOS netstat writes address.port
    for line in netstat_output.splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[0].startswith("tcp") and parts[4] == target and parts[5] == "ESTABLISHED":
            return True
    return False


def connection_open(ip: str, port: int) -> bool:
    """Is there an ESTABLISHED TCP connection to ip:port? Raises OSError if it cannot tell."""
    try:
        out = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True,
                             timeout=5).stdout
    except subprocess.SubprocessError as e:
        raise OSError("netstat failed: %s" % e)
    return rdp_connected(out, ip, port)


class Activity:
    """Tells macOS the user is active, like a key press would (resets the idle timer)."""

    def __init__(self):
        self.proc = None

    def declare(self):
        if self.proc is not None and self.proc.poll() is None:
            return  # previous one still running
        try:
            # -u: declare user activity; -t 1: release the assertion after 1 s
            self.proc = subprocess.Popen(["caffeinate", "-u", "-t", "1"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.proc = None


def after_display_init(log):
    if not hide_from_dock():
        log("Could not hide Python from the Dock (harmless).")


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
