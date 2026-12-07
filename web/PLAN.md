# HomeEasy Web: remote AC control from the Nexus 5

Status (2026-12-07): **installed on the Nexus 5.** Phases 0–5 done.
Change on 2026-12-07: the e-mail PIN tunnel (`--allowed-mail`) was dropped, see section 4. The tunnel is now public and the app password is the lock.
Next: Phase 6 (router) and Phase 7 (verify, reboot test).

## 1. Goal

- Control the AC from outside the apartment, in a phone or PC browser.
- The server runs on the Nexus 5 (`192.168.0.57`). It sits on the same Wi-Fi as the AC (`192.168.0.5`).
- The web page has the same features as the desktop app (`src/HomeEasy.Desktop`). The iOS app is out of scope.
- Cost: 0 €. No paid domain, no paid plan, no open router port.
- The AlcoCount bot on the phone must keep working unchanged.

## 2. Decisions

| Topic | Choice | Why |
|---|---|---|
| Language | **Python 3 standard library only** | Python is already on the phone. No `pip`, so the bot's `.venv` is never touched. Low RAM. |
| Protocol | Reuse `tools/heproto.py` | Already tested against the real AC. No fourth copy of the protocol. |
| Frontend | `index.html` + `app.js` + `style.css`, plain HTML/CSS/JS, no build step | Served by the same Python process. Separate files keep the strict CSP (no inline script). |
| Internet exposure | **Cloudflare Quick Tunnel** (public, `cloudflared tunnel --url`) | Free. No Cloudflare account and no domain. Outbound only: no router port. |
| Lock | App password login in the web server | The only lock (section 4). `tunnel.sh` refuses to start without a password hash. |
| URL after restart | Sent by **LocalServerBot** (`D:\IdeaProjects\LocalServerBot`, private repo `Zeykuguz/localserver-bot`), also on demand with `/url` | The free tunnel URL changes on every restart. |
| Port | `8088`, localhost only | |
| App session | 30 days | |
| Tailscale | Not used | |
| Deploy | CI/CD like AlcoCount: push → GitHub Actions tests → `web-production` branch → phone cron deploys | |

## 3. Architecture

```
 Your phone / laptop (anywhere)
        │  HTTPS
        ▼
 Cloudflare edge  (public HTTPS, no login of its own)
        │  outbound tunnel, opened by the phone (no inbound port)
        ▼
 Nexus 5, Termux
   actunnel (cloudflared) ──►  127.0.0.1:8088  acweb (web/server.py)
        │ new URL                                │  login (password + session cookie)
        ▼                                        │  serves the page + JSON API
   ~/.tunnel-url + localbot notify               │  polls the AC every 5 s
        ▼                                        ▼
   Telegram (you)                       AC 192.168.0.5  TCP 12416 (home LAN)
```

- `acweb` listens on **127.0.0.1 only**. Other devices on the LAN cannot reach it. Only `cloudflared` on the same phone can.
- `acweb` is the only process on the phone that talks to the AC. One lock; a fresh TCP connection per operation (like `tools/he.py`), with one retry. Several browser tabs share the cached state.
- The leftover-timer rule (`should_clear_timer`, same as `ShouldClearTimer` in `AcState.cs`) runs **on the server** on every poll, so it works with no browser open. Timers started from the web are remembered in `~/homeeasy-web/state.json`, so a server restart does not cancel them.

## 4. Security model

What an attacker must get past, in order:

1. **The URL.** A random `*.trycloudflare.com` name, new on every restart. Not a security control by itself.
2. **App password.** The only real lock, so use a long, unique password.
   - Stored as a PBKDF2-SHA256 hash (random salt, 600 000 iterations) in `~/homeeasy-web/.env`. At least 12 characters.
   - Login gives a random 32-byte session token in a cookie: `HttpOnly; Secure; SameSite=Strict; Path=/`, valid 30 days. Logout deletes it on the server. Sessions live in memory: a restart logs you out.
   - Brute force: after 5 wrong passwords, **all** logins are blocked for 15 minutes. Counted globally, not per IP, so changing IP doesn't help.
   - CSRF: `SameSite=Strict`, and every `POST` must be `Content-Type: application/json`. A cross-site page can't send that without a CORS preflight, which this server never allows.
3. **Input validation.** Only allow-listed fields and ranges (setpoint 16–30, fixed fan/mode/swing lists, timer 1–1440 min, AC IP must be a private LAN address). Invalid input is rejected before anything is sent to the AC. Raw frames are never accepted.

Headers on every response: `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.

Failed logins are logged with the visitor's IP (`CF-Connecting-IP`): `grep 'failed login' $PREFIX/var/log/sv/acweb/current`.

We **do not**: forward router ports, put SSH (8022) through the tunnel, or start the tunnel without a password hash.

**Why there is no e-mail PIN (tested 2026-12-07):** with `--allowed-mail` the PIN worked, but the browser never kept the tunnel's session cookie (Chrome, also incognito: the cookie list stayed empty). Page loads still passed, because each one silently re-authorized through `login.trycloudflare.com`. Every later request (login POST, AC commands, even background GETs) got `401 Unauthorized` from Cloudflare and never reached the server. For two layers again, use option B in section 9 (own domain + standard Cloudflare Access).

Accepted weak points: Quick Tunnels have no uptime guarantee (Cloudflare: for testing and development); the URL changes after each restart; the phone runs Android 7 with a 2021 patch level, which is why nothing on it accepts inbound internet connections.

## 5. Features (parity with the desktop app)

| Desktop | Web |
|---|---|
| Host, Discover, Connect | "Connection" panel: AC IP, Connect, Discover (UDP broadcast from the phone) |
| Indoor temperature | Large number at the top |
| Power ON/OFF | Toggle. **Power ON also clears timers**, like the desktop app |
| Light ON/OFF | Toggle next to Power |
| Setpoint − / + | 16–30 °C |
| Mode, Fan, Vertical / Horizontal swing | Same lists as the desktop enums |
| Eco, Sleep, Health, Aux heat / Dry | Checkboxes |
| Off timer | Presets 15 min–12 h, or type `90` / `1.5 h`. Start, Cancel, remaining time |
| Leftover timer clearing | Server side (section 3) |
| Status line, refresh every 5 s | Same |
| Tray icon, single instance | Not needed in a browser |

Mobile-first: one column, 44 px+ touch targets, dark mode follows the phone.

## 6. Files

```
web/
  PLAN.md               this file
  server.py             HTTP server, auth, API, AC poller (stdlib only); `server.py hash` makes the password hash
  static/               index.html, app.js, style.css
  tests/test_web.py     unittest: timer rule (real frames), auth, lockout, CSRF, validation, HTTP end to end
  termux/install.sh     one-time install on the phone (only adds acweb, actunnel and one `# acweb` cron line)
  termux/tunnel.sh      run by actunnel: cloudflared + writes ~/.tunnel-url + notifies via localbot
  termux/deploy.sh      cron every 5 min: deploy `web-production`, health check, roll back on failure
.github/workflows/web.yml   tests, then moves `web-production` (only for changes in web/ or tools/heproto.py)
tools/heproto.py            + has_timer, set_off_timer, clear_timers, should_clear_timer
```

Run the tests: `python -m unittest discover -s web/tests -v`

Run on the PC: `python web\server.py hash` → put the line into `%USERPROFILE%\homeeasy-web\.env`, then
`python web\server.py` and open http://127.0.0.1:8088. Browsers accept the `Secure` cookie on `localhost`.
Careful: like the desktop app, the server cancels a timer it didn't start when it first sees the AC.

## 7. API

| Method | Path | Body | Returns |
|---|---|---|---|
| `GET` | `/`, `/app.js`, `/style.css` | | the page (public; it shows the login form) |
| `GET` | `/healthz` | | `ok` (public; used by deploy.sh) |
| `POST` | `/login` | `{"password": "..."}` | sets the cookie, or `401` / `429` |
| `POST` | `/logout` | `{}` | deletes the session |
| `GET` | `/api/state` | | `{host, connected, updated_at, error, note, state: {power, mode, setpoint, fan, vswing, hswing, display, eco, sleep, health, aux, indoor, off_timer: {enabled, minutes}}}` |
| `POST` | `/api/set` | one or more fields, e.g. `{"power": true}` | new snapshot. Read → change → send, like `AcClient.UpdateAsync` |
| `POST` | `/api/timer` | `{"minutes": 90}` or `{"minutes": null}` | new snapshot |
| `POST` | `/api/discover` | `{}` | `[{"ip": "...", "mac": "..."}]` |
| `POST` | `/api/host` | `{"host": "192.168.0.5"}` | new snapshot; saved in `state.json` |

Everything except the first two rows and `/login` needs the session cookie (`401` without it).

## 8. Steps

### Phase 0: Checks on the phone (about 15 min, before installing)

Done and passed on 2026-12-07 (cloudflared 2026.12.0). Steps 5–6 tested the e-mail PIN mode, which was dropped later (section 4).

1. `ssh nexus5`
2. `python --version` (3.10 or newer).
3. The phone reaches the AC: `python -c "import socket; socket.create_connection(('192.168.0.5',12416),3); print('ok')"`
4. Port free: `netstat -tln 2>/dev/null | grep 8088` prints nothing.
5. `pkg install cloudflared && cloudflared --version` → must be **2026.9.3 or newer** (`--allowed-mail`).
   If older: stop here and tell me. (The official `cloudflared-linux-arm` binary is a fallback, but Go binaries can fail DNS on Android.)
6. Spike test: `python -m http.server 8088 --bind 127.0.0.1` in one session,
   `cloudflared tunnel --url http://127.0.0.1:8088 --allowed-mail <your Gmail>` in another.
   Open the printed URL over **mobile data**: Cloudflare must ask for the PIN; a different e-mail must be refused. Stop both.
7. Note `free -m` and `termux-battery-status`, to compare after a week.

### Phase 1–3: Protocol, server, frontend — done

15 unit tests pass. The server was run on the PC against the real AC (read-only: login, state, static files).
Still to do on the PC: click through every control in a browser with the desktop app open next to it.

### Phase 4: LocalServerBot first

The web install uses it for the URL. See `D:\IdeaProjects\LocalServerBot\README.md`: BotFather, deploy key, `setup.sh`.

### Phase 5: Install HomeEasy Web on the phone

1. Push this repo to `main`. The **Web** workflow tests it and creates the `web-production` branch.
2. On the phone:
   ```bash
   git clone -b web-production https://github.com/Zeykuguz/homeeasy-local.git ~/homeeasy   # public: no key
   cd ~/homeeasy && bash web/termux/install.sh
   python web/server.py hash          # copy the printed line
   nano ~/homeeasy-web/.env           # ACWEB_PASSWORD_HASH=...
   sv-enable acweb; sv-enable actunnel
   ```
3. Within about 30 s Telegram shows "AC web is up: https://….trycloudflare.com". `/url` to the bot repeats it.

From then on: push to `main` → tests → `web-production` → the phone deploys within 5 minutes and restarts `acweb` only.
`actunnel` (and so the URL) restarts only when `web/termux/tunnel.sh` itself changed.

Day-to-day (from the PC):

```powershell
ssh nexus5 "export SVDIR=/data/data/com.termux/files/usr/var/service; sv status acweb actunnel"
ssh nexus5 "tail -n 50 /data/data/com.termux/files/usr/var/log/sv/acweb/current"
ssh nexus5 "tail -n 20 ~/acweb-deploy.log"
ssh nexus5 "cat ~/.tunnel-url"
ssh nexus5 "~/homeeasy/web/termux/deploy.sh --force"
```

### Phase 6: Router

1. DHCP reservations for the AC (`192.168.0.5`) and the Nexus 5 (`192.168.0.57`).
2. Optional: block the AC's vendor cloud `91.196.132.126` (README, Privacy).
3. Check that **no port forwarding** rule exists for the phone.

### Phase 7: Verify

1. From **mobile data**: URL → password → test every control, and check the AC reacts.
2. Security: 6 wrong passwords give "Too many wrong passwords" (and a `failed login` line in the acweb log);
   `curl https://<url>/api/state` gets `401` JSON, not the AC state;
   from the PC `curl http://192.168.0.57:8088` fails (localhost only).
3. The AlcoCount bot still answers `/start`; `sv status alcobot` is `run`.
4. Reboot the phone: `sshd`, `alcobot`, `localbot`, `acweb`, `actunnel` come back, and the new URL arrives on Telegram.
5. After a week: compare RAM and battery temperature with Phase 0.
6. Add `localbot`, `acweb`, `actunnel` to the Obsidian note `Nexus5 Server.md`.

**Rollback** (leaves the bots untouched):
`sv-disable acweb actunnel; rm -rf $PREFIX/var/service/acweb $PREFIX/var/service/actunnel ~/homeeasy ~/homeeasy-web ~/.tunnel-url`,
then delete the `# acweb` line with `crontab -e`.

## 9. Alternatives (if Phase 0 fails, or later)

| Option | Cost | Pros | Cons |
|---|---|---|---|
| **A. Public Quick Tunnel + app password** (chosen) | 0 | No account, no domain | One lock only; URL changes after each restart; no uptime guarantee |
| A2. Protected Quick Tunnel (`--allowed-mail`) | 0 | E-mail PIN in front | **Tried, does not work**: no session is kept, so logins and commands get 401 (section 4) |
| **B. Named Cloudflare Tunnel + Cloudflare Access** (best upgrade) | about 10 €/year for a domain; Tunnel and Access are free | Two locks again (Access PIN + app password), fixed URL, configurable sessions | Needs a domain on Cloudflare DNS. Same server; only `tunnel.sh` changes |
| C. Tailscale / Funnel | 0 | Nothing public (C) or fixed `*.ts.net` URL (Funnel) | Only an unofficial userspace build runs in Termux on Android 7. Declined for now |

## 10. Risks

| Risk | Effect | Mitigation |
|---|---|---|
| Someone finds the URL and guesses passwords | Access to the AC | Random URL that changes on restart, long password, 5-try global lockout, failed-login log. Upgrade: option B |
| Someone locks you out on purpose (5 wrong tries every 15 min) | You can't log in for a while | Needs the URL first. Restart `actunnel` for a new URL |
| Quick Tunnel drops (no uptime guarantee) | No remote access until restart | runit restarts it; the new URL comes on Telegram |
| Android kills Termux | Everything stops, the bots too | Wake lock + battery optimization off (open item in the Nexus notes) |
| Web and desktop app change the AC at the same moment | One change can overwrite the other | Each change is read → change → send; the window is about 100 ms. Accepted |
| Server start cancels a timer it didn't set | A timer set from the desktop app before the server (re)started is cancelled | Same rule as the desktop app at its start. Accepted |
