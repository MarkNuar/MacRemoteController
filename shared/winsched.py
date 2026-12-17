"""Windows Task Scheduler helpers shared by the sender's and the receiver's autostart.

Uses schtasks.exe with a task XML, so it works where PowerShell scripts are blocked.
Creating a task for your own account normally needs no admin rights, but company policy
can forbid it. Standard library only.
"""
from __future__ import annotations

import getpass
import os
import subprocess
import sys
import tempfile
from typing import Iterable
from xml.sax.saxutils import escape

APP = "RemotePad"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)

# Task Scheduler result codes, as schtasks prints them (decimal).
RESULT_CODES = {
    "0": "last run ended normally",
    "1": "last run ended with an error: see the log",
    "267009": "running now",               # 0x41301 SCHED_S_TASK_RUNNING
    "267011": "has not run yet",           # 0x41303 SCHED_S_TASK_HAS_NOT_RUN
    "267014": "stopped by the user",       # 0x41306 SCHED_S_TASK_TERMINATED
    "-1073741510": "closed with Ctrl+C or the window was closed",  # 0xC000013A
}


def user_id() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    return "%s\\%s" % (domain, user) if domain else user


def pythonw() -> str:
    """pythonw.exe next to the running interpreter: runs without a console window."""
    candidate = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return candidate if os.path.exists(candidate) else sys.executable


def task_xml(description: str, script: str, log_path: str, remote_connect: bool) -> str:
    """Task that runs `script --log log_path` as the current user at logon and, if
    remote_connect, each time someone reconnects to this account over RDP. If the
    program is already running, a new trigger does nothing (IgnoreNew)."""
    uid = escape(user_id())
    args = '"%s" --log "%s"' % (os.path.join(ROOT, script), log_path)
    triggers = """    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{uid}</UserId>
    </LogonTrigger>
""".format(uid=uid)
    if remote_connect:
        triggers += """    <SessionStateChangeTrigger>
      <Enabled>true</Enabled>
      <StateChange>RemoteConnect</StateChange>
      <UserId>{uid}</UserId>
    </SessionStateChangeTrigger>
""".format(uid=uid)
    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{description}</Description>
  </RegistrationInfo>
  <Triggers>
{triggers}  </Triggers>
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
""".format(description=escape(description), triggers=triggers, uid=uid, cmd=escape(pythonw()),
           args=escape(args), root=escape(ROOT))


def schtasks(*args):
    return subprocess.run(["schtasks", *args], capture_output=True, text=True)


def install(task: str, xml: str, log_path: str, old_tasks: Iterable[str] = ()):
    for old in old_tasks:  # tasks from before the rename
        if schtasks("/Query", "/TN", old).returncode == 0:
            schtasks("/End", "/TN", old)
            schtasks("/Delete", "/TN", old, "/F")
            print("Removed the old task \"%s\"." % old)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-16") as f:
            f.write(xml)
        r = schtasks("/Create", "/TN", task, "/XML", path, "/F")
    finally:
        os.remove(path)
    if r.returncode != 0:
        sys.exit("Creating the task failed: %s\nFall back to the Startup folder (see README)."
                 % (r.stderr or r.stdout).strip())
    schtasks("/Run", "/TN", task)


def uninstall(task: str):
    schtasks("/End", "/TN", task)
    r = schtasks("/Delete", "/TN", task, "/F")
    print("Stopped and removed." if r.returncode == 0 else (r.stderr or r.stdout).strip())


def status(task: str, log_path: str):
    r = schtasks("/Query", "/TN", task, "/V", "/FO", "LIST")
    if r.returncode != 0:
        print("Not installed.")
        return
    # schtasks repeats the whole block once per trigger: show each field once.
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
    print("Log: %s" % log_path)
