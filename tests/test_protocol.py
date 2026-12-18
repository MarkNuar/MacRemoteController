"""Protocol tests. Run from the repository root: python3 -m unittest -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared import protocol as p  # noqa: E402

KEY = b"0123456789abcdef0123456789abcdef"
STATE = p.PadState(buttons=p.BUTTONS["A"] | p.BUTTONS["DPAD_UP"], lt=10, rt=255,
                   lx=-32768, ly=32767, rx=123, ry=-456)
T0 = 1_800_000_000_000  # fixed "now" in Unix ms


class FakeClocks:
    def __init__(self):
        self.wall = T0
        self.mono = 100.0

    def advance(self, seconds):
        self.wall += int(seconds * 1000)
        self.mono += seconds


def make_validator(clocks, **kw):
    return p.Validator(KEY, clock=lambda: clocks.wall, monotonic=lambda: clocks.mono, **kw)


class EncodeDecode(unittest.TestCase):
    def test_round_trip(self):
        data = p.encode(KEY, 0xDEADBEEF, 7, STATE, time_ms=T0)
        self.assertEqual(len(data), p.PACKET_SIZE)
        pkt = p.decode(KEY, data)
        self.assertEqual((pkt.session, pkt.seq, pkt.time_ms, pkt.state), (0xDEADBEEF, 7, T0, STATE))

    def test_out_of_range_values_are_clamped(self):
        wild = p.PadState(buttons=0xFFFFF, lt=-5, rt=999, lx=-99999, ly=99999)
        st = p.decode(KEY, p.encode(KEY, 1, 1, wild, time_ms=T0)).state
        self.assertEqual(st, p.PadState(buttons=p.ALL_BUTTONS, lt=0, rt=255, lx=-32768, ly=32767))

    def test_wrong_key(self):
        data = p.encode(KEY, 1, 1, STATE, time_ms=T0)
        with self.assertRaisesRegex(p.InvalidPacket, "HMAC"):
            p.decode(b"another-key-another-key!", data)

    def test_every_tampered_byte_is_rejected(self):
        data = p.encode(KEY, 1, 1, STATE, time_ms=T0)
        for i in range(len(data)):
            bad = bytearray(data)
            bad[i] ^= 0x01
            with self.assertRaises(p.InvalidPacket, msg="byte %d" % i):
                p.decode(KEY, bytes(bad))

    def test_bad_length_magic_version(self):
        data = p.encode(KEY, 1, 1, STATE, time_ms=T0)
        for bad, reason in [(data[:-1], "length"), (data + b"\0", "length"), (b"", "length"),
                            (b"XX" + data[2:], "magic"),
                            (data[:2] + bytes([p.PROTOCOL_VERSION + 1]) + data[3:], "version")]:
            with self.assertRaisesRegex(p.InvalidPacket, reason):
                p.decode(KEY, bad)

    def test_short_key_refused(self):
        with self.assertRaises(ValueError):
            p.key_from_config("short")
        self.assertEqual(p.key_from_config("x" * 16), b"x" * 16)


class ValidatorRules(unittest.TestCase):
    def setUp(self):
        self.c = FakeClocks()
        self.v = make_validator(self.c)

    def pkt(self, session, seq, offset_ms=0, state=STATE):
        return p.encode(KEY, session, seq, state, time_ms=self.c.wall + offset_ms)

    def test_first_packet_starts_session(self):
        pkt, why = self.v.check(self.pkt(1, 1))
        self.assertEqual(why, "new session")
        self.assertEqual(pkt.state, STATE)
        self.assertEqual(self.v.check(self.pkt(1, 2))[1], "ok")

    def test_invalid_is_dropped_and_does_not_change_state(self):
        self.v.check(self.pkt(1, 5))
        bad = bytearray(self.pkt(1, 6))
        bad[-1] ^= 1
        pkt, why = self.v.check(bytes(bad))
        self.assertIsNone(pkt)
        self.assertTrue(why.startswith("invalid"))
        self.assertEqual(self.v.check(self.pkt(1, 6))[1], "ok")

    def test_replay_of_same_packet_dropped(self):
        data = self.pkt(1, 1)
        self.v.check(data)
        self.assertEqual(self.v.check(data), (None, "replay / out of order"))

    def test_out_of_order_dropped(self):
        late = self.pkt(1, 2)
        self.v.check(self.pkt(1, 3))
        self.assertEqual(self.v.check(late), (None, "replay / out of order"))
        self.assertEqual(self.v.check(self.pkt(1, 4))[1], "ok")

    def test_gaps_are_fine(self):
        self.v.check(self.pkt(1, 1))
        self.assertEqual(self.v.check(self.pkt(1, 50))[1], "ok")

    def test_sender_restart_is_accepted(self):
        self.v.check(self.pkt(1, 1000))
        self.c.advance(0.5)
        pkt, why = self.v.check(self.pkt(2, 1))  # new session, seq starts over
        self.assertEqual(why, "new session")
        self.assertEqual(self.v.check(self.pkt(2, 2))[1], "ok")

    def test_quick_restart_waits_until_old_session_is_silent(self):
        self.v.check(self.pkt(1, 1))
        self.c.advance(0.1)
        self.assertEqual(self.v.check(self.pkt(2, 1)), (None, "another sender is active"))
        self.c.advance(0.2)  # 0.3 s since session 1's last packet > takeover (0.25 s)
        self.assertEqual(self.v.check(self.pkt(2, 2))[1], "new session")

    def test_two_senders_at_once_first_one_keeps_the_pad(self):
        for seq in range(1, 20):
            self.assertEqual(self.v.check(self.pkt(1, seq))[1], "new session" if seq == 1 else "ok")
            self.assertEqual(self.v.check(self.pkt(2, seq)), (None, "another sender is active"))
            self.c.advance(1 / 120)

    def test_old_session_cannot_come_back(self):
        old = [self.pkt(1, i) for i in range(1, 4)]
        for d in old[:2]:
            self.v.check(d)
        self.c.advance(0.5)
        self.v.check(self.pkt(2, 1))
        self.assertEqual(self.v.check(old[2]), (None, "another sender is active"))
        self.c.advance(0.5)  # session 2 now silent, but session 1's packets are older
        self.assertEqual(self.v.check(old[2]), (None, "old session"))
        self.assertEqual(self.v.check(old[0]), (None, "old session"))

    def test_stale_and_future_timestamps_dropped(self):
        self.assertTrue(self.v.check(self.pkt(1, 1, offset_ms=-11_000))[1].startswith("stale"))
        self.assertTrue(self.v.check(self.pkt(1, 1, offset_ms=+11_000))[1].startswith("stale"))
        self.assertEqual(self.v.check(self.pkt(1, 1, offset_ms=-9_000))[1], "new session")

    def test_replay_much_later_is_stale(self):
        data = self.pkt(1, 1)
        self.c.advance(60)
        v2 = make_validator(self.c)  # e.g. receiver restarted, no memory of session 1
        self.assertTrue(v2.check(data)[1].startswith("stale"))

    def test_skew_check_can_be_disabled(self):
        v = make_validator(self.c, max_skew=0)
        self.assertEqual(v.check(self.pkt(1, 1, offset_ms=-3_600_000))[1], "new session")

    def test_restart_with_clock_behind_is_accepted_after_idle(self):
        self.v.check(self.pkt(1, 1))
        self.c.advance(0.5)
        # Sender restarted, but its clock was set back 1 s: dropped at first...
        self.assertEqual(self.v.check(self.pkt(2, 1, offset_ms=-1000)), (None, "old session"))
        # ...and accepted once nothing has been accepted for idle_reset seconds.
        self.c.advance(2.5)
        self.assertEqual(self.v.check(self.pkt(2, 2, offset_ms=-1000))[1], "new session")


class Rumble(unittest.TestCase):
    SESSION = 0x1111
    ORIGIN = 0x2222

    def setUp(self):
        self.clocks = FakeClocks()
        self.v = p.RumbleValidator(KEY, self.SESSION, takeover=1.0, monotonic=lambda: self.clocks.mono)

    def pkt(self, seq, large=10, small=20, session=None, origin=None, key=KEY):
        return p.encode_rumble(key, self.SESSION if session is None else session,
                               self.ORIGIN if origin is None else origin, seq, large, small)

    def test_round_trip_and_clamp(self):
        data = p.encode_rumble(KEY, 1, 2, 3, 300, -4)
        self.assertEqual(len(data), p.RUMBLE_SIZE)
        self.assertEqual(p.decode_rumble(KEY, data), p.RumblePacket(1, 2, 3, 255, 0))

    def test_packet_types_do_not_mix(self):
        with self.assertRaises(p.InvalidPacket):
            p.decode_rumble(KEY, p.encode(KEY, 1, 1, STATE, time_ms=T0))
        with self.assertRaises(p.InvalidPacket):
            p.decode(KEY, p.encode_rumble(KEY, 1, 2, 3, 4, 5))

    def test_accepts_own_session_in_order(self):
        pkt, result = self.v.check(self.pkt(1))
        self.assertEqual((pkt.large, pkt.small, result), (10, 20, "new origin"))
        self.assertEqual(self.v.check(self.pkt(2))[1], "ok")

    def test_drops_bad_hmac_other_session_and_replay(self):
        self.assertTrue(self.v.check(self.pkt(1, key=b"x" * 32))[1].startswith("invalid"))
        self.assertEqual(self.v.check(self.pkt(1, session=0x9999))[1], "other session")
        self.v.check(self.pkt(5))
        self.assertEqual(self.v.check(self.pkt(5))[1], "replay / out of order")
        self.assertEqual(self.v.check(self.pkt(4))[1], "replay / out of order")

    def test_receiver_restart_takes_over_after_silence(self):
        self.v.check(self.pkt(50))
        self.clocks.advance(0.5)
        self.assertEqual(self.v.check(self.pkt(1, origin=0x3333))[1], "another receiver is active")
        self.clocks.advance(1.0)
        self.assertEqual(self.v.check(self.pkt(1, origin=0x3333))[1], "new origin")
        self.assertEqual(self.v.check(self.pkt(2, origin=0x3333))[1], "ok")


class RumbleSchedule(unittest.TestCase):
    def sends(self, r, motors, times):
        return [t for t in times if r.due(motors, t)]

    def test_on_state_repeats_until_changed(self):
        r = p.RumbleRepeater(repeat=0.1, stop_repeats=3)
        self.assertEqual(self.sends(r, (100, 0), [0.0, 0.05, 0.1, 0.15, 0.2]), [0.0, 0.1, 0.2])
        self.assertAlmostEqual(r.next_due(), 0.3)

    def test_change_is_sent_at_once(self):
        r = p.RumbleRepeater(repeat=0.1)
        r.due((100, 0), 0.0)
        self.assertTrue(r.due((100, 50), 0.01))

    def test_off_is_sent_a_fixed_number_of_times(self):
        r = p.RumbleRepeater(repeat=1.0, stop_repeats=3)  # whole and half seconds: exact in binary
        r.due((100, 0), 0.0)
        times = [0.5 + 0.5 * i for i in range(10)]
        self.assertEqual(self.sends(r, p.RUMBLE_OFF, times), [0.5, 1.5, 2.5])
        self.assertIsNone(r.next_due())

    def test_reset_resends_current_state(self):
        r = p.RumbleRepeater(repeat=0.1, stop_repeats=1)
        self.assertTrue(r.due(p.RUMBLE_OFF, 0.0))
        self.assertFalse(r.due(p.RUMBLE_OFF, 1.0))
        r.reset()
        self.assertTrue(r.due(p.RUMBLE_OFF, 1.01))


if __name__ == "__main__":
    unittest.main()
