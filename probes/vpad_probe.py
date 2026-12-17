"""Virtual gamepad probe: is a ViGEm Xbox 360 pad visible inside this RDP session?

Run this on the Windows PC, *inside* the RDP session (opened from the sender machine):

  pip install vgamepad          (its installer also offers to install ViGEmBus)
  python vpad_probe.py [--seconds 30]

What it does:
  1. Lists the XInput slots that are connected before the pad exists.
  2. Creates a virtual Xbox 360 pad and checks that a new XInput slot appears.
  3. Presses A, moves the left stick and pulls RT, then reads them back through
     XInput, the same API games use. A match means games in this session can see the pad.
  4. Keeps the pad alive and animated for --seconds, so you can also check it by eye:
     Win+R -> joy.cpl, or a gamepad tester web page in a browser inside the session.
"""
import argparse
import ctypes
import math
import os
import sys
import time
from ctypes import wintypes

if sys.platform != "win32":
    sys.exit("Run this on the Windows PC, inside the RDP session.")


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


XINPUT_GAMEPAD_A = 0x1000


def load_xinput():
    for name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
        try:
            return ctypes.WinDLL(name)
        except OSError:
            pass
    sys.exit("Could not load any XInput DLL.")


XInput = load_xinput()


def read_slots():
    """Return {slot: XINPUT_GAMEPAD} for every connected XInput slot."""
    out = {}
    for i in range(4):
        st = XINPUT_STATE()
        if XInput.XInputGetState(i, ctypes.byref(st)) == 0:
            out[i] = st.Gamepad
        # 1167 = ERROR_DEVICE_NOT_CONNECTED
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=float, default=30.0, help="how long to keep the pad alive")
    a = p.parse_args()

    session = os.environ.get("SESSIONNAME", "?")
    print("Windows session: %s %s" % (session, "(RDP)" if session.upper().startswith("RDP") else "(not RDP: run this inside the RDP session for a real test)"))

    try:
        import vgamepad as vg
    except ImportError:
        sys.exit("vgamepad is not installed: pip install vgamepad")

    before = read_slots()
    print("XInput slots connected before: %s" % (sorted(before) or "none"))

    try:
        pad = vg.VX360Gamepad()
    except Exception as e:  # vgamepad raises if ViGEmBus is missing
        sys.exit("Could not create the virtual pad (is ViGEmBus installed?): %r" % e)
    print("Virtual Xbox 360 pad created.")

    new_slots = []
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        new_slots = sorted(set(read_slots()) - set(before))
        if new_slots:
            break
        time.sleep(0.1)

    if not new_slots:
        print("XInput sees no new slot in this session.")
        print("RESULT: FAIL - the pad exists but XInput in this session does not see it.")
        print("(Still check joy.cpl by eye while the pad stays alive.)")
        slot = None
    else:
        slot = new_slots[0]
        print("New XInput slot: %d" % slot)

        pad.press_button(button=vg.XUSB_BUTTON.XUSB_GAMEPAD_A)
        pad.left_joystick(x_value=20000, y_value=-12000)
        pad.right_trigger(value=200)
        pad.update()
        time.sleep(0.2)
        gp = read_slots().get(slot)
        ok = (gp is not None and gp.wButtons & XINPUT_GAMEPAD_A
              and gp.sThumbLX == 20000 and gp.sThumbLY == -12000 and gp.bRightTrigger == 200)
        if gp is not None:
            print("Read back: buttons=0x%04x LX=%d LY=%d RT=%d" % (gp.wButtons, gp.sThumbLX, gp.sThumbLY, gp.bRightTrigger))
        print("RESULT: PASS - XInput in this session sees the pad's input." if ok
              else "RESULT: PARTIAL - slot appeared but the read-back values do not match.")
        pad.reset()
        pad.update()

    print("Keeping the pad alive for %.0f s: left stick circles, A blinks. Check joy.cpl or a web gamepad tester now." % a.seconds)
    t0 = time.monotonic()
    try:
        while time.monotonic() - t0 < a.seconds:
            t = time.monotonic() - t0
            pad.left_joystick_float(x_value_float=math.cos(t * 2), y_value_float=math.sin(t * 2))
            if int(t * 2) % 2:
                pad.press_button(button=vg.XUSB_BUTTON.XUSB_GAMEPAD_A)
            else:
                pad.release_button(button=vg.XUSB_BUTTON.XUSB_GAMEPAD_A)
            pad.update()
            time.sleep(1 / 60)
    except KeyboardInterrupt:
        pass
    pad.reset()
    pad.update()
    print("Done; the pad is removed when this script exits.")


if __name__ == "__main__":
    main()
