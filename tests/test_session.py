"""Tests for the Mac-side session helpers. Run from the repository root: python3 -m unittest -v"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mac import session  # noqa: E402

# Shaped like macOS `netstat -an -p tcp` output; addresses are made up.
NETSTAT = """Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)
tcp4       0      0  192.168.0.20.49483     203.0.113.10.443       ESTABLISHED
tcp4       0      0  10.8.0.5.49394         10.1.2.3.3389          ESTABLISHED
tcp4       0      0  10.8.0.5.49395         10.1.2.4.3389          TIME_WAIT
tcp4       0      0  *.3389                 *.*                    LISTEN
tcp6       0      0  fe80::1%lo0.49152      fe80::1%lo0.3389       ESTABLISHED
"""


class RdpConnected(unittest.TestCase):
    def test_established_connection_found(self):
        self.assertTrue(session.rdp_connected(NETSTAT, "10.1.2.3", 3389))

    def test_other_states_do_not_count(self):
        self.assertFalse(session.rdp_connected(NETSTAT, "10.1.2.4", 3389))  # TIME_WAIT

    def test_wrong_port_or_host(self):
        self.assertFalse(session.rdp_connected(NETSTAT, "10.1.2.3", 443))
        self.assertFalse(session.rdp_connected(NETSTAT, "10.1.2.33", 3389))

    def test_prefix_of_another_address_does_not_match(self):
        # "10.1.2.3.3389" must not match a connection to 110.1.2.3
        text = "tcp4 0 0 10.8.0.5.1 110.1.2.3.3389 ESTABLISHED\n"
        self.assertFalse(session.rdp_connected(text, "10.1.2.3", 3389))

    def test_gateway_on_443(self):
        self.assertTrue(session.rdp_connected(NETSTAT, "203.0.113.10", 443))

    def test_empty_output(self):
        self.assertFalse(session.rdp_connected("", "10.1.2.3", 3389))


class Activity(unittest.TestCase):
    def test_rate_limited(self):
        with mock.patch.object(session.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = 0
            act = session.UserActivity()
            act.declare(100.0)
            act.declare(110.0)   # within 30 s: skipped
            act.declare(131.0)   # after 30 s: declared again
            self.assertEqual(popen.call_count, 2)
            popen.assert_called_with(["caffeinate", "-u", "-t", "1"],
                                     stdout=session.subprocess.DEVNULL, stderr=session.subprocess.DEVNULL)

    def test_missing_caffeinate_is_ignored(self):
        with mock.patch.object(session.subprocess, "Popen", side_effect=OSError):
            session.UserActivity().declare(0.0)  # no exception


if __name__ == "__main__":
    unittest.main()
