#!/usr/bin/env python3
"""Rumble probe: can the sender make the controller vibrate through pygame-ce (SDL)?

Run on the sender machine with the controller connected:

  python3 probes/rumble_probe.py [--strength 0.6]

It opens the first game controller and plays four one-second steps:
low-frequency motor only, high-frequency motor only, both, then a short pulse train
(the way the sender would refresh rumble from packets). For each step it prints whether
SDL accepted the request. "accepted" means SDL has a rumble driver for this controller
on this connection; whether you actually felt it is the real test.
"""
import argparse
import functools
import os
import time

print = functools.partial(print, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--strength", type=float, default=0.6, help="motor strength 0..1 (default 0.6)")
    a = p.parse_args()
    s = max(0.0, min(1.0, a.strength))

    os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    try:
        import pygame
        from pygame._sdl2 import controller
    except ImportError:
        raise SystemExit("pygame-ce is not installed: python3 -m pip install -r sender/requirements.txt")

    pygame.display.init()
    controller.init()
    print("pygame-ce %s, SDL %s" % (pygame.version.ver, ".".join(map(str, pygame.get_sdl_version()))))

    pad = None
    deadline = time.monotonic() + 5.0
    while pad is None and time.monotonic() < deadline:
        pygame.event.get()
        for i in range(controller.get_count()):
            if controller.is_controller(i):
                pad = controller.Controller(i)
                break
        else:
            time.sleep(0.2)
    if pad is None:
        raise SystemExit("No game controller found (waited 5 s). Connect it and try again.")
    print("Controller: %s" % pad.name)

    def step(label, low, high, ms):
        pygame.event.get()
        ok = pad.rumble(low, high, ms)
        print("  %-28s %s" % (label, "accepted" if ok else "REFUSED (no rumble support on this path)"))
        time.sleep(ms / 1000.0 + 0.4)
        return ok

    print("Rumble steps (feel for each one):")
    results = [
        step("low-frequency motor, 1 s", s, 0.0, 1000),
        step("high-frequency motor, 1 s", 0.0, s, 1000),
        step("both motors, 1 s", s, s, 1000),
    ]
    # Pulse train: refresh a 250 ms rumble every 100 ms for 1 s, then stop refreshing.
    # It should feel continuous and end about 250 ms after the last refresh.
    pygame.event.get()
    ok = True
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        ok = pad.rumble(s, s, 250) and ok
        time.sleep(0.1)
        pygame.event.get()
    print("  %-28s %s" % ("refreshed 250 ms pulses, 1 s", "accepted" if ok else "REFUSED"))
    results.append(ok)
    time.sleep(0.6)
    pad.stop_rumble()

    print()
    if all(results):
        print("RESULT: SDL accepted every request. If you felt all four steps, rumble works.")
    elif any(results):
        print("RESULT: partial - SDL accepted only some requests (see above).")
    else:
        print("RESULT: FAIL - SDL has no rumble for this controller on this connection.")
        print("  Try the other connection (USB cable vs Bluetooth).")
    pygame.quit()


if __name__ == "__main__":
    main()
