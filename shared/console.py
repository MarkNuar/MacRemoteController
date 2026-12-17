"""Timestamped output, optionally to a log file (used when started at login)."""
from __future__ import annotations

import os
import sys
import time
from typing import Optional


def setup(log_path: Optional[str]) -> None:
    """Send stdout and stderr (including tracebacks) to log_path, appending."""
    if not log_path:
        return
    log_path = os.path.expanduser(log_path)
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    f = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f


def log(*args) -> None:
    if sys.stdout is None:  # pythonw.exe without --log
        return
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)
