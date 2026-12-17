# CLAUDE.md

## What this is

A gamepad forwarder: a controller on the user's Mac drives a virtual Xbox 360 pad on
their office Windows PC. The Mac reaches the PC over a corporate VPN, and the user
works on the PC through Windows App (RDP). Use cases include Unreal Engine, but the
pad must work system-wide (XInput), so it is a ViGEmBus device, not an engine plugin.

## Layout

- `mac/sender.py`: reads the controller with pygame-ce (SDL GameController mapping),
  polls at `rate_hz`, sends on change plus a `keepalive_hz` heartbeat. `--fake`, `--show`.
- `windows/receiver.py`: validates packets, drives vgamepad `VX360Gamepad`, releases
  all inputs after `timeout_ms` of silence. `--dry-run` prints instead (any OS).
- `shared/protocol.py`: packet format, HMAC, `Validator` (replay/order/session rules).
  The docstring at the top is the spec; keep it in sync.
- `shared/config.py`: loads `config.json` (git-ignored); `config.example.json` is the template.
- `tests/test_protocol.py`: `python3 -m unittest -v` from the repo root.
- `shared/console.py`: timestamped output; `--log FILE` redirects stdout/stderr (needed
  under pythonw.exe and launchd, which have no console).
- `mac/autostart.py`: LaunchAgent (`install|uninstall|status|show`), KeepAlive, logs to
  `~/Library/Logs/MacRemoteController/`. Uses the interpreter that runs it (`sys.executable`).
- `windows/autostart.py`: Task Scheduler task via `schtasks /XML` (not PowerShell, which
  company policy often blocks). Triggers: logon + RDP RemoteConnect; IgnoreNew so one
  copy only; runs pythonw.exe, logs to `%LOCALAPPDATA%\MacRemoteController\`.
- `mac/session.py`: `RdpWatcher` (background thread, `netstat -an -p tcp` every 2 s,
  ESTABLISHED to `rdp_host`:`rdp_port`) and `UserActivity` (`caffeinate -u -t 1`, at most
  every 30 s on controller input). Tested in `tests/test_session.py`.
- `mac/start_sender.command`, `windows/start_receiver.bat`: double-click launchers.
- `probes/`: the stand-alone UDP and virtual-pad checks run before building.

## Constraints

- The Mac has **Python 3.9** (Xcode's). Keep all code 3.9-compatible: no `match`, no
  `X | Y` type unions at runtime, no `tomllib` (that is why config is JSON).
- `shared/` and the tests use the standard library only. pygame-ce is imported only in
  the real sender path, vgamepad only in the real receiver path, so `--fake` and
  `--dry-run` need neither.
- Scripts are run by path (`python3 mac/sender.py`), so each inserts the repo root
  into `sys.path`.
- Never commit `config.json`; it holds the shared key.

## Facts established on the real setup (2026-12-17)

- UDP 45000 from Mac to PC passes the VPN: 1200/1200 packets at 120 Hz, 0% loss, but
  7 reordered, so dropping out-of-order packets matters. The PC sees the Mac's VPN
  address as the source, not its home-network address.
- A ViGEm Xbox 360 pad created inside the RDP session (`SESSIONNAME=RDP-Tcp#0`) is
  visible through XInput in that session (slot 0), with correct buttons, sticks and triggers.
- The user's controller is a Google Stadia Controller; SDL maps it as a GameController.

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
  When a session ends the sender releases inputs and re-execs itself (`os.execv`), because
  pygame cannot be unloaded: asleep it uses ~16 MB instead of ~83 MB.
- Sleep: SDL holds a PreventUserIdleDisplaySleep assertion by default ("Python using
  SDL_DisableScreenSaver"); `SDL_VIDEO_ALLOW_SCREENSAVER=1` removes it. Instead, controller
  input declares user activity, so the Mac sleeps on its normal idle timer after play.
- Dock icon: `pygame.display.init()` registers Python as a regular (Foreground) app with a
  Dock icon, and the registration outlives the `execv` restart. `SDL_MAC_BACKGROUND_APP`
  did not help; `session.hide_from_dock()` sets the NSApp activation policy to Accessory
  via ctypes/libobjc right after display init (verified: lsappinfo type "UIElement").
- `--log` also redirects file descriptors 1 and 2, so native SDL/macOS messages land in the log.
- Validator: same session needs a higher seq; a new session takes over only after the
  current one has been silent for `timeout_ms` (prevents two senders fighting) and
  only if its timestamp is newer, unless nothing was accepted for `idle_reset`
  (recovers from clock jumps). `max_clock_skew_s` bounds replay after a receiver restart.

## Verified on the real setup (2026-12-17)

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
- Not yet observed: whether the receiver survives an RDP disconnect + reconnect (the
  RemoteConnect trigger restarts it if not), and whether controller-only play keeps the
  Mac awake past its idle timer (`caffeinate -u` on input).
