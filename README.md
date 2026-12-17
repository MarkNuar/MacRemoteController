# MacRemoteController

Use a game controller connected to your **Mac** on a **Windows PC** you work on
remotely over RDP (Windows App / Remote Desktop) and a VPN.

RDP forwards keyboard and mouse but not game controllers. This project reads the
controller on the Mac and sends its state over UDP to the PC. There, a virtual
**Xbox 360 controller** (ViGEmBus) plays it back. Windows sees an ordinary XInput
pad, so it works in every game and app, including Unreal Engine.

```
 Mac                                                 Windows PC (RDP session)
┌──────────────────┐   UDP 45000, ~120 packets/s   ┌──────────────────────────┐
│ controller       │   HMAC-signed, over the VPN   │ receiver.py              │
│  → sender.py     │ ────────────────────────────▶ │  → virtual Xbox 360 pad  │
└──────────────────┘                               └──────────────────────────┘
```

- Low latency: the controller is read 120 times a second, and every change goes out on the next read.
- Little traffic: about 17 KB/s while you play, about 3 KB/s while idle.
- Only active when needed: the sender sleeps until Windows App opens a Remote Desktop session to the PC, and goes back to sleep when the session ends.
- Light on the Mac: about 3% of one CPU core while you play, less while the controller is untouched, close to nothing while asleep.
- Lets the Mac sleep normally: it never holds the Mac awake, but controller input counts as activity, like a key press, so the Mac stays awake while you play.
- Safe failure: if packets stop for 250 ms, the PC releases every button and stick.
- Packets are signed with a shared key. Forged, replayed and out-of-order packets are dropped.
- The sender keeps reading the controller while Windows App has focus.

## Requirements

| | Mac | Windows PC |
|---|---|---|
| OS | macOS 11 or later | Windows 10 or 11 |
| Python | 3.9 or later | 3.9 or later |
| Packages | `pygame-ce` | `vgamepad` + the ViGEmBus driver (driver install needs admin rights) |
| Network | can reach the PC (e.g. over the VPN) | allows inbound UDP on the chosen port |

## Setup

### 1. Get the code on both machines

```bash
git clone https://github.com/<you>/MacRemoteController.git
```

On the PC you only need the `shared/` and `windows/` folders plus `config.json`. Copy them
with the same layout, for example through the RDP shared folder.

### 2. Create `config.json`

Copy `config.example.json` to `config.json` in the repository root, then fill in:

- **`host`**: the PC's IP address, as seen from the Mac.
- **`key`**: a shared secret that signs every packet. Generate one with
  ```bash
  python3 -c "import secrets; print(secrets.token_hex(32))"
  ```

**Both machines need the identical `config.json`.** It is git-ignored, so the key is
never committed. Do not share it.

### 3. Mac

```bash
pip3 install -r mac/requirements.txt
```

### 4. Windows PC

1. Install Python from [python.org](https://www.python.org/downloads/windows/). Tick
   **"Add python.exe to PATH"** in the installer.
2. Install vgamepad. Its installer also offers to install the ViGEmBus driver; accept:
   ```
   pip install -r windows\requirements.txt
   ```
3. Allow inbound UDP in the firewall (admin PowerShell, once):
   ```powershell
   New-NetFirewallRule -DisplayName "MacRemoteController" -Direction Inbound -Protocol UDP -LocalPort 45000 -Action Allow
   ```

## Running

Run the receiver **inside the RDP session** (not at the PC's physical console), then the sender:

| | Double-click | Or from a terminal |
|---|---|---|
| Windows | `windows\start_receiver.bat` | `python windows\receiver.py` |
| Mac | `mac/start_sender.command` | `python3 mac/sender.py` |

Check the pad on the PC with Win+R → `joy.cpl`, or a web gamepad tester.

The sender sleeps until it sees a Remote Desktop connection from this Mac to the PC
(`host`, port 3389). It then forwards the controller, and goes back to sleep within about
2 seconds after the session ends. While asleep it reads no controller and sends nothing.

Stopping the sender (Ctrl+C), ending the session, or turning the controller off all release
every input on the PC at once. If the network or the sender dies, the receiver releases them
after 250 ms. You can connect or disconnect the controller while the sender runs.

## Start automatically

Each side has an `autostart.py` with the commands `install`, `uninstall`, `status` and `show`
(`show` prints what would be installed).

**Mac**: a LaunchAgent starts the sender at login and restarts it if it exits. Combined with
the Remote Desktop check, the controller then works whenever you are connected to the PC,
with nothing to start by hand.

```bash
python3 mac/autostart.py install
```

Run it with the same `python3` you installed pygame-ce for. Log:
`~/Library/Logs/MacRemoteController/sender.log`.

**Windows**: a Task Scheduler task runs the receiver without a console window. It starts at
logon and on every RDP reconnect, and never starts a second copy.

```
python windows\autostart.py install
```

Run it inside the RDP session. Log: `%LOCALAPPDATA%\MacRemoteController\receiver.log`.

If company policy does not let you create scheduled tasks, use the Startup folder instead:
press Win+R, type `shell:startup`, and place a shortcut to `windows\start_receiver.bat` there.

## Testing each side alone

| Command | What it does |
|---|---|
| `python3 mac/sender.py --fake` | sends a moving test pattern; no controller or pygame needed |
| `python3 mac/sender.py --show` | also prints the controller state and the packet rate |
| `python3 mac/sender.py --always` | forwards even without a Remote Desktop session (`--fake` implies this) |
| `python windows\receiver.py --dry-run` | prints what arrives instead of driving a pad; runs on any OS |
| `python3 -m unittest -v` | protocol tests (standard library only) |

To test everything on one machine: start `windows/receiver.py --dry-run`, then run
`mac/sender.py --fake --host 127.0.0.1`.

The `probes/` folder has two standalone checks for a new setup:
- `udp_probe.py` checks that UDP reaches the PC, and measures loss and reordering.
- `vpad_probe.py` checks that a virtual pad is visible inside the RDP session.

## Configuration reference

| Key | Default | Meaning |
|---|---|---|
| `host` | (required) | PC address the sender sends to |
| `port` | `45000` | UDP port |
| `key` | (required) | shared secret, at least 16 characters |
| `bind` | `0.0.0.0` | address the receiver listens on |
| `rate_hz` | `120` | how often the sender reads the controller; changes are sent on the next read |
| `keepalive_hz` | `20` | sender's packet rate while nothing changes |
| `idle_after_s` | `10` | after the controller has been untouched this long, the sender reads it less often |
| `require_rdp` | `true` | sender only forwards while a Remote Desktop session to the PC is open |
| `rdp_host` | same as `host` | address Windows App connects to; set it to the gateway's address if your company uses a Remote Desktop gateway |
| `rdp_port` | `3389` | Remote Desktop port; usually `443` through a gateway |
| `idle_rate_hz` | `40` | how often the sender reads the controller while idle; the first input after a pause can take up to 25 ms longer; set it equal to `rate_hz` to turn idle mode off |
| `timeout_ms` | `250` | receiver releases all inputs after this long without a valid packet |
| `max_clock_skew_s` | `10` | receiver drops packets whose timestamp is further than this from its own clock; `0` disables |

Both programs accept `--config PATH` and `--log FILE`.

## How the protocol works

Each 52-byte packet carries the **full** controller state: buttons, triggers and sticks
in XInput format. A lost packet is simply replaced by the next one, so nothing is
retransmitted. The exact layout is documented in [`shared/protocol.py`](shared/protocol.py).

- **Version byte**: packets from another protocol version are dropped.
- **HMAC-SHA256** with the shared key, truncated to 16 bytes: anything not signed with the key is dropped.
- **Session id and sequence number**: each sender start picks a random session id. Within a
  session, a packet whose number is not higher than the last accepted one is dropped
  (replayed or reordered).
- **Sender restart**: a new session takes over once the previous one has been silent for
  `timeout_ms`. A second sender running at the same time is ignored instead of fighting
  over the pad.
- **Timestamps**: an old session cannot come back, and packets far from the receiver's clock
  are dropped. Both clocks only need to be roughly right, which network time handles.

Every 5 seconds, the receiver logs how many packets it dropped and why.

## Logs

| | Started automatically | Started by hand |
|---|---|---|
| Mac sender | `~/Library/Logs/MacRemoteController/sender.log` | printed in the Terminal window |
| Windows receiver | `%LOCALAPPDATA%\MacRemoteController\receiver.log` | printed in the console window |

To follow the Mac log live: `tail -f ~/Library/Logs/MacRemoteController/sender.log`. On Windows,
paste `%LOCALAPPDATA%\MacRemoteController` into the Explorer address bar to open the folder.
`autostart.py status` on either side also prints the log path. Any run can write to a file
with `--log FILE`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Receiver shows nothing | Check `host`, the firewall rule and the VPN. `probes/udp_probe.py` tests the path on its own. |
| `bad HMAC (wrong key?)` | The two `config.json` files have different keys. |
| `stale: clock differs by …` | One machine's clock is wrong. Fix it, or raise or disable `max_clock_skew_s`. |
| `another sender is active` | A second sender is running, for example the autostart copy plus a manual one. Stop one. |
| Sender stays on `No Remote Desktop session` while you are connected | Run `netstat -an -p tcp \| grep ESTABLISHED` while connected and look for the PC's address. If Windows App goes through a gateway (port 443), set `rdp_host` and `rdp_port` to it. Or set `require_rdp` to `false`. |
| Sender finds no controller, or input stops when another app has focus | Allow your terminal (or Python, for the LaunchAgent) under System Settings → Privacy & Security → Input Monitoring, then restart it. |
| `Could not create the virtual pad` | The ViGEmBus driver is not installed. |

## Project layout

```
mac/        sender.py, session.py, autostart.py, start_sender.command, requirements.txt
windows/    receiver.py, autostart.py, start_receiver.bat, requirements.txt
shared/     protocol.py (packet format and validation), config.py, console.py
tests/      protocol tests
probes/     standalone network and virtual-pad checks
```

## License

[MIT](LICENSE)
