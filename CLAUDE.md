# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Local-only (no cloud) control of HomeEasy / Adentech Wi-Fi air conditioners (Cooper&Hunter CH-S12FTXN-E2wf).
Clients talk straight to the AC on the LAN. The real AC is at `192.168.0.5`.

## Commands

```powershell
dotnet build                                   # whole solution (HomeEasy.sln)
dotnet test                                    # xUnit tests in src/HomeEasy.Protocol.Tests
dotnet test --filter "FullyQualifiedName~AcStateTests.<Method>"   # one test
dotnet run --project src\HomeEasy.Desktop      # run the WPF app
.\publish.ps1                                  # self-contained single-file publish\HomeEasyLocal.exe
```

iOS (needs a Mac; on Windows use CI): `cd ios/HomeEasyKit && swift test`.
CI: `.github/workflows/ios.yml` runs on pushes under `ios/` (or `gh workflow run ios.yml`): swift test → `xcodegen generate` from `ios/project.yml` → unsigned build → `HomeEasyLocal.ipa` artifact. There is no checked-in `.xcodeproj`.

Python tools (3.10+), useful for poking the real AC:
```powershell
python tools\he.py discover
python tools\he.py status 192.168.0.5
python tools\he.py set 192.168.0.5 power=on mode=cool temp=22
```

## Architecture

The same protocol is implemented **three times** (the Python one is also used by the web app), and they must stay in sync:

| | C# | Swift | Python |
|---|---|---|---|
| Frame/state | `src/HomeEasy.Protocol/AcState.cs` | `ios/HomeEasyKit/.../ACState.swift` | `tools/heproto.py` |
| Transport | `AcClient.cs` (TCP, retry, lock) | `ACClient.swift` (TCP + subnet scan) | `heproto.py` |
| Discovery | `Discovery.cs` (UDP broadcast) | `ACClient.scan` (TCP sweep of /24) | `heproto.py` |

`docs/PROTOCOL.md` is the source of truth for the wire format (UDP 12414 discovery, TCP 12416 control, 21-byte frames, field bit map with bit 0 = MSB, checksum = sum of bytes 0..19 & 0xFF). Update it when you learn something new about the device.

Key protocol model: a state object wraps the raw 21-byte frame, and properties read/write bit fields in place. A command is the last status reply with byte 3 set to `0x01`, fields changed and the checksum recomputed (`ToCommand`). `UpdateAsync`/`update` = read status → mutate → send. Never build a command from scratch.

Shared behaviour rule: **leftover timer clearing.** After the AC's off timer fires, the AC still reports the timer as armed (0 min), and powering on would re-arm it. `ShouldClearTimer` / `shouldClearTimer` decides when to cancel it. Both UIs call it on each poll (`MainWindow.xaml.cs`, `ios/App/ContentView.swift`). Byte 6 bit 2 (`TimerFlag`) is status only: the AC ignores writes to it.

UIs:
- Desktop: WPF app `src/HomeEasy.Desktop` (assembly `HomeEasyLocal`). Single instance via a named mutex in `App.xaml.cs`, polls every 5 s, tray icon (WinForms `NotifyIcon`), settings in `%AppData%\HomeEasyLocal\settings.json`.
- iOS: SwiftUI app in `ios/App` (iOS 15+) using the `HomeEasyKit` Swift package. Sideloaded, not on the App Store.

Web (`web/`, see `web/PLAN.md`):
- `web/server.py`: stdlib-only Python server that runs on the Nexus 5 under Termux. It imports `tools/heproto.py`, so changes there affect the web app. It listens on 127.0.0.1:8088 behind a public Cloudflare Quick Tunnel (the app password is the only lock; `--allowed-mail` was dropped because its sessions don't persist, see `web/PLAN.md` §4), polls the AC every 5 s and applies the leftover-timer rule on the server.
- The UI is `web/static/` (no inline script, because the CSP is strict).
- Statistics: `web/history.py` stores samples in SQLite (`~/homeeasy-web/history.db`) and derives sessions from them. `web/report.py` builds the text and the chart for a range (session/day/week). `web/chart.py` draws the PNG with only `zlib` and a built-in 5x7 font that has just the characters the chart uses; add a glyph before you use a new character. The web page (`/api/stats`, `/api/chart.png`) and LocalServerBot share the same report.
- Alerts: `web/alerts.py` (window open, 3 h on then every 2 h, night without timer, weekly summary), checked in `Ac.refresh` on each poll; sent via `make_sender` → `localbot.py notify [--photo] [--buttons]`. Telegram buttons run `/ac off|up|down|timer|mute`, which `web/report.py` forwards to `POST /local/action` with the key from `~/homeeasy-web/local.key`; that endpoint refuses requests that carry `CF-Connecting-IP` (that is, they came through the tunnel).
- Telegram panel: `web/tgmenu.py` mirrors the Control tab. `/ac` (via `report.py main`) prints JSON `{text, buttons, edit}`; taps send `ac m <token>` (max 20 chars), which `local_call` turns into `/local/action` `set`/`settimer`/`state`. Keep it in step with `web/static/` when you add controls.
- LocalServerBot integration: `~/.localbot/commands/ac` → `web/termux/ac-report.sh` (the `/ac` command). On power off, `Ac._store` triggers `session_notifier`, which runs `localbot.py notify --photo`.
- Tests: `python -m unittest discover -s web/tests -v` (they use real frames, a fake AC, and the HTTP server on a random port).
- CD: `.github/workflows/web.yml` → `web-production` branch → the phone's cron runs `web/termux/deploy.sh`. It restarts `acweb` only; restarting `actunnel` changes the public URL.
- No `pip` dependencies: the phone shares Python with other projects.

## Conventions

- Tests use real frames captured from the AC. Add new captured frames when you change field handling, in both C# and Swift tests.
- Releases: desktop exe and `ios-vX.Y.Z` IPA are attached to GitHub releases of `Zeykuguz/homeeasy-local`.
- Never write the home Wi-Fi password to repo files; get it from the user at runtime (`docs/PLAN.md`). `tools/wifi_join.ps1` / `probe_ap.py` are re-pairing research tools (AC hotspot `SMART_xxxx`).
