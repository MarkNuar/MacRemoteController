"""Start the receiver automatically (Windows Task Scheduler).

  python receiver\\autostart.py install     # create the task and start it now
  python receiver\\autostart.py uninstall   # stop and delete the task
  python receiver\\autostart.py status      # show the task's state
  python receiver\\autostart.py show        # print the task XML without installing

The task runs as you, in your own session (which is the RDP session), when you log
on and each time you reconnect over RDP. If the receiver is already running, the
task does nothing, so there is never more than one. It runs without a console
window (pythonw.exe); output goes to %LOCALAPPDATA%\\RemotePad\\receiver.log.
Installing also removes the task from before the rename (MacRemoteController receiver).

Uses schtasks.exe, so it works where PowerShell scripts are blocked. Creating a task
for your own account normally needs no admin rights, but company policy can forbid it.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared import winsched  # noqa: E402

TASK = "RemotePad receiver"
OLD_TASKS = ["MacRemoteController receiver"]
LOG = os.path.join(winsched.LOG_DIR, "receiver.log")


def task_xml() -> str:
    return winsched.task_xml("Receives gamepad input over the network and drives a virtual Xbox 360 pad.",
                             os.path.join("receiver", "receiver.py"), LOG, remote_connect=True)


def install():
    try:
        import vgamepad  # noqa: F401
    except ImportError:
        sys.exit("vgamepad is not installed for %s\n  %s -m pip install -r receiver\\requirements.txt"
                 % (sys.executable, sys.executable))
    except Exception as e:  # vgamepad raises if ViGEmBus is missing
        sys.exit("vgamepad cannot start (is ViGEmBus installed?): %r" % e)
    if not os.path.exists(os.path.join(winsched.ROOT, "config.json")):
        sys.exit("config.json is missing in %s" % winsched.ROOT)
    winsched.install(TASK, task_xml(), LOG, OLD_TASKS)
    print("Installed and started. It also starts at logon and on every RDP reconnect.")
    print("Log: %s" % LOG)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["install", "uninstall", "status", "show"])
    a = ap.parse_args()
    if sys.platform != "win32" and a.command != "show":
        sys.exit("This script is for Windows.")
    if a.command == "show":
        sys.stdout.write(task_xml())
    elif a.command == "install":
        install()
    elif a.command == "uninstall":
        winsched.uninstall(TASK)
    else:
        winsched.status(TASK, LOG)


if __name__ == "__main__":
    main()
