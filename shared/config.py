"""Load config.json (git-ignored) from the repository root, or from --config."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields
from typing import Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join(REPO_ROOT, "config.json")


@dataclass
class Config:
    key: str
    host: str = ""                 # receiver address, used by the sender
    port: int = 45000
    bind: str = "0.0.0.0"          # receiver listen address
    rate_hz: float = 120.0         # sender: controller poll rate; changes are sent on the next poll
    keepalive_hz: float = 20.0     # sender: resend rate while nothing changes
    idle_after_s: float = 10.0     # sender: poll more slowly after the controller is untouched this long
    idle_rate_hz: float = 40.0     # sender: poll rate while idle; set equal to rate_hz to disable
    require_rdp: bool = True       # sender: only forward while a Remote Desktop session to the PC is open
    rdp_host: str = ""             # sender: address the Remote Desktop client connects to; empty = same as host
    rdp_port: int = 3389           # sender: Remote Desktop port (443 for a gateway)
    timeout_ms: int = 250          # receiver: release all inputs after this much silence
    max_clock_skew_s: float = 10.0  # receiver: drop packets whose clock differs more; 0 disables
    rumble: bool = True            # receiver sends vibration back; sender applies it to the controller


def load(path: Optional[str] = None) -> Config:
    path = path or DEFAULT_PATH
    if not os.path.exists(path):
        raise SystemExit("Config not found: %s\nCopy config.example.json to config.json and fill it in." % path)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise SystemExit("Unknown config keys in %s: %s" % (path, ", ".join(unknown)))
    if "key" not in data:
        raise SystemExit("Config %s has no 'key'." % path)
    return Config(**data)
