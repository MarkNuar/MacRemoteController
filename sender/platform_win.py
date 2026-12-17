"""Windows parts of the sender: the Remote Desktop check and user activity.

Uses the Win32 API through ctypes, so no extra package is needed. The connection check
reads the TCP table (GetTcpTable) instead of parsing netstat, whose state names are
translated on non-English Windows.
"""
from __future__ import annotations

import ctypes
import socket
import struct

MIB_TCP_STATE_ESTAB = 5
ERROR_INSUFFICIENT_BUFFER = 122
_ROW = struct.Struct("<IIIII")  # MIB_TCPROW: state, local addr, local port, remote addr, remote port


def tcp_table_has(table: bytes, ip: str, port: int) -> bool:
    """True if a MIB_TCPTABLE buffer holds an ESTABLISHED connection to ip:port.

    Addresses are stored in network byte order, ports in the low 16 bits, also in
    network byte order, so both are read from the raw bytes.
    """
    want_ip = socket.inet_aton(ip)
    (count,) = struct.unpack_from("<I", table, 0)
    for i in range(count):
        off = 4 + i * _ROW.size
        if off + _ROW.size > len(table):
            break
        (state,) = struct.unpack_from("<I", table, off)
        remote_ip = table[off + 12:off + 16]
        (remote_port,) = struct.unpack_from(">H", table, off + 16)
        if state == MIB_TCP_STATE_ESTAB and remote_ip == want_ip and remote_port == port:
            return True
    return False


def _get_tcp_table() -> bytes:
    iphlpapi = ctypes.windll.iphlpapi
    size = ctypes.c_uint32(0)
    for _ in range(5):  # the table can grow between the two calls
        buf = ctypes.create_string_buffer(max(size.value, 4))
        err = iphlpapi.GetTcpTable(buf, ctypes.byref(size), False)
        if err == 0:
            return buf.raw
        if err != ERROR_INSUFFICIENT_BUFFER:
            raise OSError("GetTcpTable failed with error %d" % err)
    raise OSError("GetTcpTable: table kept growing")


def connection_open(ip: str, port: int) -> bool:
    """Is there an ESTABLISHED TCP connection to ip:port? Raises OSError if it cannot tell."""
    try:
        return tcp_table_has(_get_tcp_table(), ip, port)
    except AttributeError as e:  # not on Windows
        raise OSError(str(e))


class _MOUSEINPUT(ctypes.Structure):
    # LONG and DWORD are 32-bit on Windows (fixed-width types here, so tests mean the same anywhere)
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32),
                ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    # MOUSEINPUT is the largest member of the INPUT union, so this has the right size.
    _fields_ = [("type", ctypes.c_uint32), ("mi", _MOUSEINPUT)]


INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001


class Activity:
    """Tells Windows the user is active, like a key press would.

    Controller input does not reset Windows' idle timer, so without this the screen
    could turn off or lock while you play. Sends a mouse move of zero pixels: it
    resets the idle timer (sleep, display and lock) and moves nothing.
    """

    def declare(self):
        try:
            inp = _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(dwFlags=MOUSEEVENTF_MOVE))
            ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
        except (AttributeError, OSError):
            pass  # not on Windows, or input blocked (e.g. the screen is locked)


def after_display_init(log):
    pass
