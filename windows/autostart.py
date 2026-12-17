"""Start the receiver automatically (Windows Task Scheduler).

  python windows\\autostart.py install     # create the task and start it now
  python windows\\autostart.py uninstall   # stop and delete the task
  python windows\\autostart.py status      # show the task's state
  python windows\\autostart.py show        # print the task XML without installing

The task runs as you, in your own session (which is the RDP session), when you log
on and each time you reconnect over RDP. If the receiver is already running, the
task does nothing, so there is never more than one. It runs without a console
window (pythonw.exe); output goes to %LOCALAPPDATA%\\MacRemoteController\\receiver.log.

Uses schtasks.exe, so it works where PowerShell scripts are blocked. Creating a task
for your own account normally needs no admin rights, but company policy can forbid it.
"""
from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

TASK = "MacRemoteController receiver"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "MacRemoteController", "receiver.log")


def user_id() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    return "%s\\%s" % (domain, user) if domain else user


def pythonw() -> str:
    candidate = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return candidate if os.path.exists(candidate) else sys.executable


def task_xml() -> str:
    uid = escape(user_id())
    args = '"%s" --log "%s"' % (os.path.join(ROOT, "windows", "receiver.py"), LOG)
    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Receives gamepad input from the Mac and drives a virtual Xbox 360 pad.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{uid}</UserId>
    </LogonTrigger>
    <SessionStateChangeTrigger>
      <Enabled>true</Enabled>
      <StateChange>RemoteConnect</StateChange>
      <UserId>{uid}</UserId>
    </SessionStateChangeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{uid}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{cmd}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{root}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
""".format(uid=uid, cmd=escape(pythonw()), args=escape(args), root=escape(ROOT))


def schtasks(*args):
    return subprocess.run(["schtasks", *args], capture_output=True, text=True)


def install():
    try:
        import vgamepad  # noqa: F401
    except ImportError:
        sys.exit("vgamepad is not installed for %s\n  %s -m pip install -r windows\\requirements.txt"
                 % (sys.executable, sys.executable))
    except Exception as e:  # vgamepad raises if ViGEmBus is missing
        sys.exit("vgamepad cannot start (is ViGEmBus installed?): %r" % e)
    if not os.path.exists(os.path.join(ROOT, "config.json")):
        sys.exit("config.json is missing in %s" % ROOT)
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-16") as f:
            f.write(task_xml())
        r = schtasks("/Create", "/TN", TASK, "/XML", path, "/F")
    finally:
        os.remove(path)
    if r.returncode != 0:
        sys.exit("Creating the task failed: %s\nFall back to the Startup folder (see README)."
                 % (r.stderr or r.stdout).strip())
    schtasks("/Run", "/TN", TASK)
    print("Installed and started. It also starts at logon and on every RDP reconnect.")
    print("Log: %s" % LOG)


def uninstall():
    schtasks("/End", "/TN", TASK)
    r = schtasks("/Delete", "/TN", TASK, "/F")
    print("Stopped and removed." if r.returncode == 0 else (r.stderr or r.stdout).strip())


def status():
    r = schtasks("/Query", "/TN", TASK, "/V", "/FO", "LIST")
    if r.returncode != 0:
        print("Not installed.")
        return
    # schtasks repeats the whole block once per trigger (logon + RDP reconnect): show it once.
    seen = set()
    for line in r.stdout.splitlines():
        field, _, value = line.partition(":")
        field, value = field.strip(), value.strip()
        if field not in ("Status", "Last Run Time", "Last Result", "Task To Run") or field in seen:
            continue
        seen.add(field)
        if field == "Last Result" and value in RESULT_CODES:
            line += "  (%s)" % RESULT_CODES[value]
        print(line)
    print("Log: %s" % LOG)


# Task Scheduler result codes, as schtasks prints them (decimal).
RESULT_CODES = {
    "0": "last run ended normally",
    "1": "last run ended with an error: see the log",
    "267009": "running now",               # 0x41301 SCHED_S_TASK_RUNNING
    "267011": "has not run yet",           # 0x41303 SCHED_S_TASK_HAS_NOT_RUN
    "267014": "stopped by the user",       # 0x41306 SCHED_S_TASK_TERMINATED
    "-1073741510": "closed with Ctrl+C or the window was closed",  # 0xC000013A
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["install", "uninstall", "status", "show"])
    a = ap.parse_args()
    if sys.platform != "win32" and a.command != "show":
        sys.exit("This script is for Windows.")
    if a.command == "show":
        sys.stdout.write(task_xml())
    else:
        {"install": install, "uninstall": uninstall, "status": status}[a.command]()


if __name__ == "__main__":
    main()
