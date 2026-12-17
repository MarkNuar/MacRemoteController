#!/usr/bin/env python3
"""Start the sender automatically at login (macOS LaunchAgent).

  python3 mac/autostart.py install     # start now and at every login; restart if it exits
  python3 mac/autostart.py uninstall   # stop it and remove the LaunchAgent
  python3 mac/autostart.py status      # is it running?
  python3 mac/autostart.py show        # print the LaunchAgent file without installing

Run it with the same python3 that has pygame-ce installed: that interpreter is the
one the LaunchAgent will use. Output goes to ~/Library/Logs/MacRemoteController/sender.log.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys

LABEL = "local.macremotecontroller.sender"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLIST = os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)
LOG = os.path.expanduser("~/Library/Logs/MacRemoteController/sender.log")
DOMAIN = "gui/%d" % os.getuid()


def plist_bytes() -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, os.path.join(ROOT, "mac", "sender.py"), "--log", LOG],
        "WorkingDirectory": ROOT,
        "RunAtLoad": True,
        "KeepAlive": True,          # restart if it exits for any reason
        "ThrottleInterval": 10,     # but at most once every 10 s
        "ProcessType": "Interactive",  # no timer throttling: keeps the 120 Hz loop steady
    })


def launchctl(*args, check=False):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=check)


def install():
    try:
        import pygame  # noqa: F401
    except ImportError:
        sys.exit("pygame-ce is not installed for %s\n  %s -m pip install -r mac/requirements.txt"
                 % (sys.executable, sys.executable))
    if not os.path.exists(os.path.join(ROOT, "config.json")):
        sys.exit("config.json is missing in %s" % ROOT)
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    launchctl("bootout", "%s/%s" % (DOMAIN, LABEL))  # replace an older install, if any
    with open(PLIST, "wb") as f:
        f.write(plist_bytes())
    r = launchctl("bootstrap", DOMAIN, PLIST)
    if r.returncode != 0:
        sys.exit("launchctl bootstrap failed: %s" % (r.stderr or r.stdout).strip())
    print("Installed and started. It will also start at every login.")
    print("Log: %s" % LOG)


def uninstall():
    launchctl("bootout", "%s/%s" % (DOMAIN, LABEL))
    if os.path.exists(PLIST):
        os.remove(PLIST)
    print("Stopped and removed.")


def status():
    r = launchctl("print", "%s/%s" % (DOMAIN, LABEL))
    if r.returncode != 0:
        print("Not installed.")
        return
    seen = set()
    for line in r.stdout.splitlines():
        line = line.strip()
        field = line.split(" =")[0]
        # launchctl also prints nested "state =" lines for sub-sections: keep the first of each
        if field in ("state", "pid", "last exit code", "runs") and field not in seen:
            seen.add(field)
            print(line)
    print("Log: %s" % LOG)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["install", "uninstall", "status", "show"])
    a = ap.parse_args()
    if sys.platform != "darwin" and a.command != "show":
        sys.exit("This script is for macOS.")
    if a.command == "show":
        sys.stdout.write(plist_bytes().decode())
    else:
        {"install": install, "uninstall": uninstall, "status": status}[a.command]()


if __name__ == "__main__":
    main()
