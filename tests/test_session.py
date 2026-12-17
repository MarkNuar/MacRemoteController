"""Tests for the sender's session helpers (both platforms; run on any OS).
Run from the repository root: python3 -m unittest -v"""
import os
import socket
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sender import platform_mac, platform_win, session  # noqa: E402

# Shaped like macOS `netstat -an -p tcp` output; addresses are made up.
NETSTAT = """Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)
tcp4       0      0  192.168.0.20.49483     203.0.113.10.443       ESTABLISHED
tcp4       0      0  10.8.0.5.49394         10.1.2.3.3389          ESTABLISHED
tcp4       0      0  10.8.0.5.49395         10.1.2.4.3389          TIME_WAIT
tcp4       0      0  *.3389                 *.*                    LISTEN
tcp6       0      0  fe80::1%lo0.49152      fe80::1%lo0.3389       ESTABLISHED
"""


class MacRdpConnected(unittest.TestCase):
    def test_established_connection_found(self):
        self.assertTrue(platform_mac.rdp_connected(NETSTAT, "10.1.2.3", 3389))

    def test_other_states_do_not_count(self):
        self.assertFalse(platform_mac.rdp_connected(NETSTAT, "10.1.2.4", 3389))  # TIME_WAIT

    def test_wrong_port_or_host(self):
        self.assertFalse(platform_mac.rdp_connected(NETSTAT, "10.1.2.3", 443))
        self.assertFalse(platform_mac.rdp_connected(NETSTAT, "10.1.2.33", 3389))

    def test_prefix_of_another_address_does_not_match(self):
        # "10.1.2.3.3389" must not match a connection to 110.1.2.3
        text = "tcp4 0 0 10.8.0.5.1 110.1.2.3.3389 ESTABLISHED\n"
        self.assertFalse(platform_mac.rdp_connected(text, "10.1.2.3", 3389))

    def test_gateway_on_443(self):
        self.assertTrue(platform_mac.rdp_connected(NETSTAT, "203.0.113.10", 443))

    def test_empty_output(self):
        self.assertFalse(platform_mac.rdp_connected("", "10.1.2.3", 3389))


def tcp_table(rows):
    """A MIB_TCPTABLE buffer as GetTcpTable fills it on (little-endian) Windows.
    Each row: (state, local ip, local port, remote ip, remote port)."""
    out = struct.pack("<I", len(rows))
    for state, lip, lport, rip, rport in rows:
        out += struct.pack("<I", state)
        out += socket.inet_aton(lip) + struct.pack(">H", lport) + b"\0\0"
        out += socket.inet_aton(rip) + struct.pack(">H", rport) + b"\0\0"
    return out


ESTAB, TIME_WAIT, LISTEN = 5, 11, 2
TABLE = tcp_table([
    (LISTEN, "0.0.0.0", 3389, "0.0.0.0", 0),
    (ESTAB, "192.168.0.20", 49483, "203.0.113.10", 443),
    (ESTAB, "10.8.0.5", 49394, "10.1.2.3", 3389),
    (TIME_WAIT, "10.8.0.5", 49395, "10.1.2.4", 3389),
    (ESTAB, "10.8.0.5", 3389, "10.1.2.5", 50000),  # incoming: the local port is 3389
])


class WinRdpConnected(unittest.TestCase):
    def test_established_connection_found(self):
        self.assertTrue(platform_win.tcp_table_has(TABLE, "10.1.2.3", 3389))
        self.assertTrue(platform_win.tcp_table_has(TABLE, "203.0.113.10", 443))

    def test_other_states_do_not_count(self):
        self.assertFalse(platform_win.tcp_table_has(TABLE, "10.1.2.4", 3389))

    def test_wrong_port_or_host(self):
        self.assertFalse(platform_win.tcp_table_has(TABLE, "10.1.2.3", 443))
        self.assertFalse(platform_win.tcp_table_has(TABLE, "10.1.2.33", 3389))

    def test_only_the_remote_end_counts(self):
        self.assertFalse(platform_win.tcp_table_has(TABLE, "10.8.0.5", 3389))

    def test_empty_or_truncated_table(self):
        self.assertFalse(platform_win.tcp_table_has(tcp_table([]), "10.1.2.3", 3389))
        self.assertFalse(platform_win.tcp_table_has(TABLE[:30], "10.1.2.3", 3389))

    def test_input_struct_size(self):
        # Must match sizeof(INPUT) in C, or SendInput rejects it: 28 on 32-bit, 40 on 64-bit.
        expected = 40 if struct.calcsize("P") == 8 else 28
        self.assertEqual(platform_win.ctypes.sizeof(platform_win._INPUT), expected)

    def test_connection_check_off_windows_raises_oserror(self):
        if sys.platform != "win32":
            with self.assertRaises(OSError):
                platform_win.connection_open("10.1.2.3", 3389)

    def test_activity_off_windows_is_harmless(self):
        if sys.platform != "win32":
            platform_win.Activity().declare()


class Watcher(unittest.TestCase):
    def test_check_result_and_errors(self):
        logs = []
        answers = [True, OSError("boom"), OSError("boom"), False]

        def check(ip, port):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        w = session.RdpWatcher("127.0.0.1", 3389, logs.append, check)
        w.check_once()
        self.assertTrue(w.active)
        w.check_once()
        w.check_once()
        self.assertTrue(w.active)       # an error keeps the previous answer
        self.assertEqual(len(logs), 1)  # and is logged once
        w.check_once()
        self.assertFalse(w.active)


class Activity(unittest.TestCase):
    def test_rate_limited(self):
        backend = mock.Mock()
        act = session.UserActivity(backend)
        act.declare(100.0)
        act.declare(110.0)   # within 30 s: skipped
        act.declare(131.0)   # after 30 s: declared again
        self.assertEqual(backend.declare.call_count, 2)

    def test_no_backend(self):
        session.UserActivity(None).declare(0.0)

    def test_mac_runs_caffeinate(self):
        with mock.patch.object(platform_mac.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = 0
            platform_mac.Activity().declare()
            popen.assert_called_with(["caffeinate", "-u", "-t", "1"],
                                     stdout=platform_mac.subprocess.DEVNULL,
                                     stderr=platform_mac.subprocess.DEVNULL)

    def test_missing_caffeinate_is_ignored(self):
        with mock.patch.object(platform_mac.subprocess, "Popen", side_effect=OSError):
            platform_mac.Activity().declare()  # no exception


if __name__ == "__main__":
    unittest.main()
