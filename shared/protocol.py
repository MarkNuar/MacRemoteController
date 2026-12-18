"""Wire protocol shared by the sender and the Windows receiver.

Every packet carries the *full* controller state, so a lost packet is simply
replaced by the next one; nothing is retransmitted.

Layout (big-endian, 52 bytes):

  offset size field
  0      2    magic      b"GP"
  2      1    version    PROTOCOL_VERSION
  3      1    flags      reserved, 0
  4      8    session    random id chosen at each sender start
  12     4    seq        packet number within the session, starts at 1
  16     8    time_ms    sender wall clock, Unix milliseconds
  24     2    buttons    XInput / XUSB button bitmask (see BUTTONS)
  26     1    lt         left trigger 0..255
  27     1    rt         right trigger 0..255
  28     8    lx ly rx ry  sticks, int16 each, XInput convention (+y is up)
  36     16   mac        HMAC-SHA256 of bytes 0..35, truncated to 16 bytes

Acceptance rules (Receiver-side, see ``Validator``):
  * wrong length, magic, version or HMAC          -> dropped ("invalid")
  * time_ms further than max_skew from local time -> dropped ("stale")
  * same session, seq <= last accepted seq        -> dropped ("replay / out of order")
  * new session while the current one sent a packet less than ``takeover``
    seconds ago                                     -> dropped ("another sender is active")
    (so two senders running at once cannot fight over the pad)
  * new session after that: accepted if its time_ms is newer than the last
    accepted packet (a sender restart), otherwise dropped ("old session").
    Once nothing was accepted for ``idle_reset`` seconds, any new session is
    accepted, so a clock that jumped backwards cannot lock the sender out.

Rumble (receiver -> sender, big-endian, 42 bytes)
-------------------------------------------------

The receiver sends these from its listening socket to the address of the last
accepted input packet, only while input is arriving. They are a separate packet
type (own magic and length), so an input packet can never pass as rumble or the
other way round.

  offset size field
  0      2    magic      b"GR"
  2      1    version    RUMBLE_VERSION
  3      1    flags      reserved, 0
  4      8    session    the sender session this is meant for (echoed)
  12     8    origin     random id chosen at each receiver start
  20     4    seq        packet number for this origin, starts at 1
  24     1    large      large (low-frequency, left) motor 0..255
  25     1    small      small (high-frequency, right) motor 0..255
  26     16   mac        HMAC-SHA256 of bytes 0..25, truncated to 16 bytes

Each packet carries the full motor state. Sending (``RumbleRepeater``): on every
change, every RUMBLE_REPEAT_S while a motor is on, and RUMBLE_STOP_REPEATS times
in all when both drop to 0. The sender runs each nonzero state for RUMBLE_HOLD_MS
only, so if packets stop the controller goes quiet by itself.

Acceptance rules (sender side, see ``RumbleValidator``):
  * wrong length, magic, version or HMAC          -> dropped ("invalid")
  * session is not the sender's own                -> dropped ("other session")
  * same origin, seq <= last accepted seq          -> dropped ("replay / out of order")
  * new origin while the current one sent a packet less than ``takeover``
    seconds ago                                     -> dropped ("another receiver is active")
"""
from __future__ import annotations

import hashlib
import hmac
import os
import struct
import time
from dataclasses import dataclass
from typing import Optional, Tuple

MAGIC = b"GP"
PROTOCOL_VERSION = 1
MAC_SIZE = 16

_HEADER = struct.Struct("!2sBBQIQ")
_STATE = struct.Struct("!HBBhhhh")
_BODY_SIZE = _HEADER.size + _STATE.size
PACKET_SIZE = _BODY_SIZE + MAC_SIZE

MIN_KEY_BYTES = 16

# XInput / XUSB button bits (identical to vgamepad.XUSB_BUTTON values).
BUTTONS = {
    "DPAD_UP": 0x0001,
    "DPAD_DOWN": 0x0002,
    "DPAD_LEFT": 0x0004,
    "DPAD_RIGHT": 0x0008,
    "START": 0x0010,
    "BACK": 0x0020,
    "LEFT_THUMB": 0x0040,
    "RIGHT_THUMB": 0x0080,
    "LEFT_SHOULDER": 0x0100,
    "RIGHT_SHOULDER": 0x0200,
    "GUIDE": 0x0400,
    "A": 0x1000,
    "B": 0x2000,
    "X": 0x4000,
    "Y": 0x8000,
}
ALL_BUTTONS = 0
for _bit in BUTTONS.values():
    ALL_BUTTONS |= _bit


@dataclass(frozen=True)
class PadState:
    buttons: int = 0
    lt: int = 0
    rt: int = 0
    lx: int = 0
    ly: int = 0
    rx: int = 0
    ry: int = 0

    def clamped(self) -> "PadState":
        return PadState(
            buttons=self.buttons & ALL_BUTTONS,
            lt=_clamp(self.lt, 0, 255),
            rt=_clamp(self.rt, 0, 255),
            lx=_clamp(self.lx, -32768, 32767),
            ly=_clamp(self.ly, -32768, 32767),
            rx=_clamp(self.rx, -32768, 32767),
            ry=_clamp(self.ry, -32768, 32767),
        )

    def describe(self) -> str:
        names = [n for n, bit in BUTTONS.items() if self.buttons & bit]
        return "buttons=[%s] LT=%d RT=%d L=(%d,%d) R=(%d,%d)" % (
            " ".join(names), self.lt, self.rt, self.lx, self.ly, self.rx, self.ry)


NEUTRAL = PadState()


@dataclass(frozen=True)
class Packet:
    session: int
    seq: int
    time_ms: int
    state: PadState


class InvalidPacket(Exception):
    pass


def _clamp(v: int, lo: int, hi: int) -> int:
    return lo if v < lo else hi if v > hi else int(v)


def key_from_config(key: str) -> bytes:
    raw = key.encode("utf-8")
    if len(raw) < MIN_KEY_BYTES:
        raise ValueError("key must be at least %d characters; generate one with: "
                         "python3 -c \"import secrets; print(secrets.token_hex(32))\"" % MIN_KEY_BYTES)
    return raw


def _mac(key: bytes, body: bytes) -> bytes:
    return hmac.new(key, body, hashlib.sha256).digest()[:MAC_SIZE]


def now_ms() -> int:
    return int(time.time() * 1000)


def new_session_id() -> int:
    return int.from_bytes(os.urandom(8), "big")


def encode(key: bytes, session: int, seq: int, state: PadState, time_ms: Optional[int] = None) -> bytes:
    s = state.clamped()
    body = _HEADER.pack(MAGIC, PROTOCOL_VERSION, 0, session, seq,
                        now_ms() if time_ms is None else time_ms) + \
        _STATE.pack(s.buttons, s.lt, s.rt, s.lx, s.ly, s.rx, s.ry)
    return body + _mac(key, body)


def decode(key: bytes, data: bytes) -> Packet:
    """Parse and authenticate one datagram. Raises InvalidPacket."""
    if len(data) != PACKET_SIZE:
        raise InvalidPacket("bad length %d" % len(data))
    if data[:2] != MAGIC:
        raise InvalidPacket("bad magic")
    if data[2] != PROTOCOL_VERSION:
        raise InvalidPacket("protocol version %d, expected %d" % (data[2], PROTOCOL_VERSION))
    body, mac = data[:_BODY_SIZE], data[_BODY_SIZE:]
    if not hmac.compare_digest(mac, _mac(key, body)):
        raise InvalidPacket("bad HMAC (wrong key?)")
    _, _, _, session, seq, time_ms = _HEADER.unpack_from(body, 0)
    fields = _STATE.unpack_from(body, _HEADER.size)
    return Packet(session, seq, time_ms, PadState(*fields).clamped())


@dataclass(frozen=True)
class RumblePacket:
    session: int
    origin: int
    seq: int
    large: int
    small: int


RUMBLE_MAGIC = b"GR"
RUMBLE_VERSION = 1
_RUMBLE_BODY = struct.Struct("!2sBBQQIBB")
RUMBLE_SIZE = _RUMBLE_BODY.size + MAC_SIZE
RUMBLE_REPEAT_S = 0.1     # receiver: resend interval while a motor is on
RUMBLE_STOP_REPEATS = 3   # receiver: how many times the "off" state is sent
RUMBLE_HOLD_MS = 250      # sender: each nonzero state runs this long unless refreshed
RUMBLE_OFF = (0, 0)


def encode_rumble(key: bytes, session: int, origin: int, seq: int, large: int, small: int) -> bytes:
    body = _RUMBLE_BODY.pack(RUMBLE_MAGIC, RUMBLE_VERSION, 0, session, origin, seq,
                             _clamp(large, 0, 255), _clamp(small, 0, 255))
    return body + _mac(key, body)


def decode_rumble(key: bytes, data: bytes) -> RumblePacket:
    """Parse and authenticate one rumble datagram. Raises InvalidPacket."""
    if len(data) != RUMBLE_SIZE:
        raise InvalidPacket("bad length %d" % len(data))
    if data[:2] != RUMBLE_MAGIC:
        raise InvalidPacket("bad magic")
    if data[2] != RUMBLE_VERSION:
        raise InvalidPacket("rumble version %d, expected %d" % (data[2], RUMBLE_VERSION))
    body, mac = data[:_RUMBLE_BODY.size], data[_RUMBLE_BODY.size:]
    if not hmac.compare_digest(mac, _mac(key, body)):
        raise InvalidPacket("bad HMAC (wrong key?)")
    _, _, _, session, origin, seq, large, small = _RUMBLE_BODY.unpack(body)
    return RumblePacket(session, origin, seq, large, small)


class RumbleValidator:
    """Sender-side filter for rumble packets addressed to ``session``."""

    def __init__(self, key: bytes, session: int, takeover: float = 1.0, monotonic=time.monotonic):
        self.key = key
        self.session = session
        self.takeover = takeover
        self._monotonic = monotonic
        self.origin: Optional[int] = None
        self.last_seq = 0
        self.last_accept = float("-inf")

    def check(self, data: bytes) -> Tuple[Optional[RumblePacket], str]:
        """Return (packet, "ok") or (packet, "new origin"), or (None, reason) when dropped."""
        try:
            pkt = decode_rumble(self.key, data)
        except InvalidPacket as e:
            return None, "invalid: %s" % e
        if pkt.session != self.session:
            return None, "other session"
        mono = self._monotonic()
        if pkt.origin == self.origin:
            if pkt.seq <= self.last_seq:
                return None, "replay / out of order"
            result = "ok"
        else:
            if self.origin is not None and mono - self.last_accept < self.takeover:
                return None, "another receiver is active"
            result = "new origin"
        self.origin = pkt.origin
        self.last_seq = pkt.seq
        self.last_accept = mono
        return pkt, result


class RumbleRepeater:
    """Receiver side: decides when to send the motor state (see the spec at the top)."""

    def __init__(self, repeat: float = RUMBLE_REPEAT_S, stop_repeats: int = RUMBLE_STOP_REPEATS):
        self.repeat = repeat
        self.stop_repeats = stop_repeats
        self.reset()

    def reset(self):
        """Forget what was sent: the next call to due() sends (e.g. for a new sender session)."""
        self.last: Optional[Tuple[int, int]] = None
        self.last_t = float("-inf")
        self.offs_left = 0

    def due(self, motors: Tuple[int, int], now: float) -> bool:
        """True if ``motors`` should be sent now; the caller then sends it."""
        if motors != self.last:
            self.last = motors
            self.offs_left = self.stop_repeats - 1 if motors == RUMBLE_OFF else 0
        elif now - self.last_t < self.repeat:
            return False
        elif motors == RUMBLE_OFF:
            if self.offs_left <= 0:
                return False
            self.offs_left -= 1
        self.last_t = now
        return True

    def next_due(self) -> Optional[float]:
        """When due() may next return True without a change, or None if not before a change."""
        if self.last is None or (self.last == RUMBLE_OFF and self.offs_left <= 0):
            return None
        return self.last_t + self.repeat


class Validator:
    """Receiver-side replay / ordering filter. Feed it every datagram."""

    def __init__(self, key: bytes, max_skew: float = 10.0, takeover: float = 0.25,
                 idle_reset: float = 2.0, clock=now_ms, monotonic=time.monotonic):
        self.key = key
        self.max_skew_ms = int(max_skew * 1000)  # 0 disables the clock check
        self.takeover = takeover
        self.idle_reset = max(idle_reset, takeover)
        self._clock = clock
        self._monotonic = monotonic
        self.session: Optional[int] = None
        self.last_seq = 0
        self.last_time_ms = 0
        self.last_accept = float("-inf")

    def check(self, data: bytes) -> Tuple[Optional[Packet], str]:
        """Return (packet, "ok"), or (None, reason) when the datagram is dropped.

        Returns "new session" instead of "ok" when a sender (re)start is accepted.
        """
        try:
            pkt = decode(self.key, data)
        except InvalidPacket as e:
            return None, "invalid: %s" % e
        if self.max_skew_ms:
            skew = pkt.time_ms - self._clock()
            if abs(skew) > self.max_skew_ms:
                return None, "stale: clock differs by %.1f s (check both clocks or max_clock_skew_s)" % (skew / 1000)
        mono = self._monotonic()
        if pkt.session == self.session:
            if pkt.seq <= self.last_seq:
                return None, "replay / out of order"
            result = "ok"
        else:
            if self.session is not None:
                silent = mono - self.last_accept
                if silent < self.takeover:
                    return None, "another sender is active"
                if silent < self.idle_reset and pkt.time_ms <= self.last_time_ms:
                    return None, "old session"
            result = "new session"
        self.session = pkt.session
        self.last_seq = pkt.seq
        self.last_time_ms = pkt.time_ms
        self.last_accept = mono
        return pkt, result
