#!/usr/bin/env python3
"""Start the sender automatically at login (macOS LaunchAgent or Windows Task Scheduler).

  python3 sender/autostart.py install     # start now and at every login
  python3 sender/autostart.py uninstall   # stop it and remove the autostart
  python3 sender/autostart.py status      # is it running?
  python3 sender/autostart.py show        # print the LaunchAgent / task XML without installing

Run it with the same Python that has pygame-ce installed: that interpreter is the one
the autostart will use (on Windows, its pythonw.exe, so there is no console window).

  macOS:   LaunchAgent, restarted if it exits; log ~/Library/Logs/RemotePad/sender.log
  Windows: Task Scheduler task at logon, one copy only; log %LOCALAPPDATA%\\RemotePad\\sender.log

Installing also removes the autostart from before the rename (MacRemoteController).
"""
from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from shared import winsched  # noqa: E402

# macOS
LABEL = "local.remotepad.sender"
OLD_LABELS = ["local.macremotecontroller.sender"]
MAC_LOG = os.path.expanduser("~/Library/Logs/RemotePad/sender.log")

# Windows
TASK = "RemotePad sender"
WIN_LOG = os.path.join(winsched.LOG_DIR, "sender.log")


def plist_path(label: str) -> str:
    return os.path.expanduser("~/Library/LaunchAgents/%s.plist" % label)


def domain() -> str:
    return "gui/%d" % os.getuid()


def plist_bytes() -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, os.path.join(ROOT, "sender", "sender.py"), "--log", MAC_LOG],
        "WorkingDirectory": ROOT,
        "RunAtLoad": True,
        "KeepAlive": True,          # restart if it exits for any reason
        "ThrottleInterval": 10,     # but at most once every 10 s
        "ProcessType": "Interactive",  # no timer throttling: keeps the 120 Hz loop steady
    })


def task_xml() -> str:
    # Logon only: the sender itself waits for a Remote Desktop session.
    return winsched.task_xml("Reads a game controller and forwards it to the RemotePad receiver "
                             "during Remote Desktop sessions.",
                             os.path.join("sender", "sender.py"), WIN_LOG, remote_connect=False)


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def check_ready():
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    try:
        import pygame  # noqa: F401
    except ImportError:
        sys.exit("pygame-ce is not installed for %s\n  %s -m pip install -r %s"
                 % (sys.executable, sys.executable, os.path.join("sender", "requirements.txt")))
    if not os.path.exists(os.path.join(ROOT, "config.json")):
        sys.exit("config.json is missing in %s" % ROOT)


def mac_remove(label: str):
    launchctl("bootout", "%s/%s" % (domain(), label))
    if os.path.exists(plist_path(label)):
        os.remove(plist_path(label))


def mac_install():
    for old in OLD_LABELS:  # LaunchAgents from before the rename
        if os.path.exists(plist_path(old)):
            mac_remove(old)
            print("Removed the old LaunchAgent %s." % old)
    os.makedirs(os.path.dirname(plist_path(LABEL)), exist_ok=True)
    os.makedirs(os.path.dirname(MAC_LOG), exist_ok=True)
    launchctl("bootout", "%s/%s" % (domain(), LABEL))  # replace an older install, if any
    with open(plist_path(LABEL), "wb") as f:
        f.write(plist_bytes())
    r = launchctl("bootstrap", domain(), plist_path(LABEL))
    if r.returncode != 0:
        sys.exit("launchctl bootstrap failed: %s" % (r.stderr or r.stdout).strip())


def mac_status():
    r = launchctl("print", "%s/%s" % (domain(), LABEL))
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
    print("Log: %s" % MAC_LOG)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["install", "uninstall", "status", "show"])
    a = ap.parse_args()
    mac = sys.platform == "darwin"
    if not mac and sys.platform != "win32" and a.command != "show":
        sys.exit("Autostart supports macOS and Windows.")
    if a.command == "show":
        sys.stdout.write(plist_bytes().decode() if mac else task_xml())
    elif a.command == "install":
        check_ready()
        if mac:
            mac_install()
        else:
            winsched.install(TASK, task_xml(), WIN_LOG)
        print("Installed and started. It will also start at every login.")
        print("Log: %s" % (MAC_LOG if mac else WIN_LOG))
    elif a.command == "uninstall":
        if mac:
            mac_remove(LABEL)
            print("Stopped and removed.")
        else:
            winsched.uninstall(TASK)
    else:
        if mac:
            mac_status()
        else:
            winsched.status(TASK, WIN_LOG)


if __name__ == "__main__":
    main()
