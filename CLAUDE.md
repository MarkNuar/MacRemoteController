# CLAUDE.md

## What this is

RemotePad (formerly MacRemoteController): a gamepad forwarder. A controller on the
sender machine (macOS or Windows) drives a virtual Xbox 360 pad on a Windows PC that
the user works on through Remote Desktop. The receiver is always Windows (it runs inside
the RDP session and needs ViGEmBus). The pad must work system-wide (XInput), so it is a
ViGEmBus device, not an engine plugin. The author's own setup: Mac sender, office PC
over a corporate VPN, Windows App as the RDP client; use cases include Unreal Engine.

## Layout

- `sender/sender.py`: reads the controller with pygame-ce (SDL GameController mapping),
  polls at `rate_hz`, sends on change plus a `keepalive_hz` heartbeat. `--fake`, `--show`, `--always`.
- `sender/session.py`: OS-independent parts. `platform()` picks `platform_mac` or
  `platform_win` (None elsewhere); `RdpWatcher` (background thread, every 2 s, calls the
  platform's `connection_open(ip, port)`); `UserActivity` (rate limit, 30 s).
- `sender/platform_mac.py`: `netstat -an -p tcp` parsing, `Activity` (`caffeinate -u -t 1`),
  `hide_from_dock()` (via `after_display_init`).
- `sender/platform_win.py`: `GetTcpTable` via ctypes (not netstat: its state names are
  localized), `Activity` (SendInput zero mouse move: resets sleep, display and lock timers;
  gamepad input does not count as activity on Windows).
- `sender/autostart.py`: macOS LaunchAgent `local.remotepad.sender` (KeepAlive, logs to
  `~/Library/Logs/RemotePad/`) or Windows task `RemotePad sender` (logon trigger only).
  Uses the interpreter that runs it (`sys.executable`; pythonw.exe on Windows).
- `receiver/receiver.py`: validates packets, drives vgamepad `VX360Gamepad`, releases
  all inputs after `timeout_ms` of silence. `--dry-run` prints instead (any OS).
- `receiver/autostart.py`: task `RemotePad receiver`, triggers logon + RDP RemoteConnect.
- `shared/winsched.py`: Task Scheduler via `schtasks /XML` (not PowerShell, which company
  policy often blocks); IgnoreNew so one copy only; runs pythonw.exe, logs to
  `%LOCALAPPDATA%\RemotePad\`. Status de-duplicates fields and decodes result codes.
- Both `install` commands remove the pre-rename autostart (`local.macremotecontroller.sender`,
  `MacRemoteController receiver`).
- `shared/protocol.py`: packet format, HMAC, `Validator` (replay/order/session rules).
  The docstring at the top is the spec; keep it in sync.
- `shared/config.py`: loads `config.json` (git-ignored); `config.example.json` is the template.
- `shared/console.py`: timestamped output; `--log FILE` redirects stdout/stderr (needed
  under pythonw.exe and launchd, which have no console).
- `tests/`: `python3 -m unittest -v` from the repo root. Both platform modules are tested
  on any OS (Windows parts with a synthetic TCP table and fixed-width ctypes structs).
- `sender/start_sender.command`, `sender/start_sender.bat`, `receiver/start_receiver.bat`: launchers.
- `probes/`: stand-alone checks: UDP path (with echo, so both directions), virtual pad,
  controller rumble (`rumble_probe.py`).

## Constraints

- The author's Mac has **Python 3.9** (Xcode's). Keep all code 3.9-compatible: no `match`,
  no `X | Y` type unions at runtime, no `tomllib` (that is why config is JSON).
- `shared/`, the platform modules and the tests use the standard library only. pygame-ce
  is imported only in the real sender path, vgamepad only in the real receiver path, so
  `--fake` and `--dry-run` need neither.
- Scripts are run by path (`python3 sender/sender.py`), so each inserts the repo root
  into `sys.path`.
- Never commit `config.json`; it holds the shared key. The repo is public.

## Facts established on the real setup (macOS sender, 2026-12-17)

- UDP 45000 from Mac to PC passes the VPN: 1200/1200 packets at 120 Hz, 0% loss, but
  7 reordered, so dropping out-of-order packets matters. The PC sees the Mac's VPN
  address as the source, not its home-network address.
- A ViGEm Xbox 360 pad created inside the RDP session (`SESSIONNAME=RDP-Tcp#0`) is
  visible through XInput in that session (slot 0), with correct buttons, sticks and triggers.
- The user's controller is a Google Stadia Controller; SDL maps it as a GameController.
- 2026-12-18: UDP from the PC back to the Mac also passes the VPN (udp_probe echoes
  1200/1200; round trip median 15 ms, p95 56 ms). The Stadia controller vibrates through
  pygame-ce `Controller.rumble` on the Mac (pygame-ce 2.5.6, SDL 2.32.10), both motors.

## Design decisions

- Full state in every packet; no retransmission or acks; one-way traffic only.
- 120 Hz poll with send-on-change and a 20 Hz keepalive (chosen over a flat 60 Hz:
  same bandwidth concern solved without adding latency). Both rates are configurable.
- Power saving (sender): after `idle_after_s` (10) with no change, poll at `idle_rate_hz`
  (40; the first input after a pause can arrive up to 25 ms later); with no controller,
  poll at 2 Hz and send nothing. Measured on the Mac with the Stadia pad untouched:
  2.8% of a core at 120 Hz vs 1.8% at 40 Hz. Not using SDL event waiting: as far as we
  know, SDL2 falls back to 1 ms polling while joysticks are open.
- Keepalive check has half a poll interval of slack, so it lands on the nearest poll
  (otherwise 20 Hz keepalive on a 40 Hz poll would come out at ~13 Hz).
- RDP gating (`require_rdp`, default on): the sender sleeps (no pygame, nothing sent) until
  an RDP TCP connection to the PC is ESTABLISHED. On the real setup Windows App connects
  directly to the PC on 3389 over the VPN (no gateway), verified with netstat 2026-12-17.
  When a session ends the sender releases inputs and, on macOS, re-execs itself (`os.execv`),
  because pygame cannot be unloaded: asleep it uses ~16 MB instead of ~83 MB. Not on Windows:
  there execv spawns a new pid, so Task Scheduler would lose track of the running copy and
  IgnoreNew would no longer prevent a second one; it calls `pygame.quit()` and keeps running.
- Sleep: SDL holds a PreventUserIdleDisplaySleep assertion by default ("Python using
  SDL_DisableScreenSaver"); `SDL_VIDEO_ALLOW_SCREENSAVER=1` removes it. Instead, controller
  input declares user activity, so the Mac sleeps on its normal idle timer after play.
- Dock icon: `pygame.display.init()` registers Python as a regular (Foreground) app with a
  Dock icon, and the registration outlives the `execv` restart. `SDL_MAC_BACKGROUND_APP`
  did not help; `platform_mac.hide_from_dock()` sets the NSApp activation policy to Accessory
  via ctypes/libobjc right after display init (verified: lsappinfo type "UIElement").
- `--log` also redirects file descriptors 1 and 2, so native SDL/macOS messages land in the log.
- Rumble (`rumble`, default on): the only receiver -> sender traffic. The receiver sends
  from its listening socket to the source address of the last accepted input packet, only
  while input arrives (so no extra firewall rule, and the sender's socket is bound at start).
  Separate packet type (`GR`, 42 bytes), echoes the sender's session; `RumbleValidator`
  checks it, `RumbleRepeater` schedules it (change, 100 ms repeat while on, 3x off). The
  sender plays each update for 250 ms, so losing packets cannot leave it vibrating.
  vgamepad's notification callback runs on ViGEm's thread: it only stores the motors and
  wakes the main loop through a socketpair.
- Validator: same session needs a higher seq; a new session takes over only after the
  current one has been silent for `timeout_ms` (prevents two senders fighting) and
  only if its timestamp is newer, unless nothing was accepted for `idle_reset`
  (recovers from clock jumps). `max_clock_skew_s` bounds replay after a receiver restart.

## Verified on the real setup (macOS sender, 2026-12-17)

- Daily use works end to end: Stadia controller → game on the PC, including while
  Windows App has focus (background input works with no extra macOS permission).
- Mac LaunchAgent installed and running; the sender sleeps until the RDP session opens
  and starts forwarding within ~2 s (seen in sender.log).
- Windows scheduled task installed and running (`autostart.py status` → 267009, running).
- The PC's copy of the code is a ZIP download (`MacRemoteController-main`), so it can lag
  behind the repo; the receiver there may refuse config keys newer than its code.

## Open items

- The PC restarted at ~2 AM on 2026-12-17, probably nightly maintenance; the user is
  asking IT. Diagnose with System event IDs 1074 (planned) vs 1001/41/6008 (crash).
- Rumble: verified over loopback on the Mac with the real controller (`--test-rumble`), not
  yet with a game on the PC (needs the new receiver there, and the vgamepad callback is untested).
- Not yet observed: whether the receiver survives an RDP disconnect + reconnect (the
  RemoteConnect trigger restarts it if not), and whether controller-only play keeps the
  Mac awake past its idle timer (`caffeinate -u` on input).
- Windows sender: written but never run on real hardware. First-run checklist: `--show`
  sees the pad while the RDP client has focus; forwarding starts and stops with the
  session (GetTcpTable check); `powercfg /requests` is empty while idle (SDL screensaver
  hint) and the screen does not lock during controller-only play (SendInput); memory
  after a session (no execv on Windows); `sender/autostart.py status` shows running.
- Rename to RemotePad: repo rename on GitHub, local folder, and reinstalling both
  autostarts (the old ones point at `mac/` and `windows/`, which no longer exist).
