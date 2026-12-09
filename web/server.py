"""HomeEasy Web: control the AC from a browser. Python standard library only (runs on the Nexus 5 in Termux).

  python web/server.py [--bind 127.0.0.1] [--port 8088]   run the server
  python web/server.py hash                               print a password hash for .env

Config (environment, or KEY=VALUE lines in $ACWEB_DIR/.env; ACWEB_DIR defaults to ~/homeeasy-web):
  ACWEB_PASSWORD_HASH  from `server.py hash` (required)
  ACWEB_AC_HOST        AC IP, default 192.168.0.5 (the UI can change it; saved in state.json)
  ACWEB_ALERTS         Telegram alerts to send, default window,long,night,weekly (see alerts.py); empty = none
  ACWEB_LOCALBOT       path of localbot.py, default ~/localbot/localbot.py
See web/PLAN.md for the design and the security model.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import heproto as hp  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alerts  # noqa: E402
import history  # noqa: E402
import report  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}
POLL_SECONDS = 5
SESSION_SECONDS = 30 * 24 * 3600
MAX_FAILURES, LOCKOUT_SECONDS = 5, 15 * 60
PBKDF2_ITERATIONS = 600_000
COOKIE = "acweb"
FANS = ["auto", "1", "2", "3", "4", "5", "6", "quiet", "turbo"]
FLAGS = ("power", "display", "eco", "sleep", "health", "aux")


# ---------- passwords and sessions ----------

def hash_password(password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"pbkdf2_sha256${iterations}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iterations))
        return hmac.compare_digest(actual, base64.b64decode(digest))
    except ValueError:
        return False


class Auth:
    """Single-user login. Failures are counted globally (not per IP): only one person may log in,
    and a global limit can't be dodged by changing IP."""

    def __init__(self, password_hash: str, clock=time.time):
        self._hash, self._clock = password_hash, clock
        self._sessions: dict[str, float] = {}
        self._failures: list[float] = []
        self._lock = threading.Lock()

    def login(self, password: str) -> str | None | bool:
        """Returns a session token, None for a wrong password, or False while locked out."""
        with self._lock:
            now = self._clock()
            self._failures = [t for t in self._failures if now - t < LOCKOUT_SECONDS]
            if len(self._failures) >= MAX_FAILURES:
                return False
            if not verify_password(password, self._hash):
                self._failures.append(now)
                return None
            self._failures.clear()
            token = secrets.token_urlsafe(32)
            self._sessions[token] = now + SESSION_SECONDS
            return token

    def valid(self, token: str | None) -> bool:
        with self._lock:
            expires = self._sessions.get(token or "")
            if expires is None:
                return False
            if expires < self._clock():
                del self._sessions[token]
                return False
            return True

    def logout(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(token or "", None)


# ---------- the AC ----------

def state_json(s: hp.State) -> dict:
    fan = "turbo" if s.turbo else "quiet" if s.quiet else ("auto" if s.fan == 0 else str(s.fan))
    return {"power": s.power, "mode": s.mode.name.lower(), "setpoint": s.setpoint, "fan": fan,
            "vswing": s.vswing, "hswing": s.hswing, "display": s.display, "eco": s.eco, "sleep": s.sleep,
            "health": s.health, "aux": s.aux, "indoor": round(s.indoor, 1),
            "off_timer": {"enabled": s.off_timer and s.off_minutes > 0 and s.power, "minutes": s.off_minutes}}


def apply_change(s: hp.State, change: dict) -> None:
    """Validates browser input against a fixed allow-list and applies it. Raises ValueError on bad input."""
    if not change:
        raise ValueError("nothing to change")
    for key, value in change.items():
        if key in FLAGS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
            setattr(s, key, value)
            if key == "power" and "display" not in change:
                s.display = value  # the light follows power, unless this request sets it itself
            if key == "power" and value:
                s.clear_timers()  # turning on from the app always starts without a timer (as the desktop app)
        elif key == "mode":
            names = [m.name.lower() for m in hp.Mode]
            if value not in names:
                raise ValueError(f"mode must be one of {names}")
            s.mode = hp.Mode[value.upper()]
        elif key == "setpoint":
            if not isinstance(value, int) or isinstance(value, bool) or not 16 <= value <= 30:
                raise ValueError("setpoint must be 16..30")
            s.setpoint = value
        elif key == "fan":
            if value not in FANS:
                raise ValueError(f"fan must be one of {FANS}")
            s.turbo, s.quiet = value == "turbo", value == "quiet"
            if value not in ("turbo", "quiet"):
                s.fan = 0 if value == "auto" else int(value)
        elif key in ("vswing", "hswing"):
            allowed = [int(v) for v in (hp.VSwing if key == "vswing" else hp.HSwing)]
            if value not in allowed or isinstance(value, bool):
                raise ValueError(f"{key} must be one of {allowed}")
            setattr(s, key, value)
        else:
            raise ValueError(f"unknown field {key}")


def parse_host(host: object) -> str:
    """Only private IPv4 addresses: the server must not be usable to reach the internet."""
    try:
        ip = ipaddress.IPv4Address(str(host).strip())
    except ValueError:
        raise ValueError("enter an IP address, e.g. 192.168.0.5") from None
    if not ip.is_private or ip.is_loopback:
        raise ValueError("the AC must have a private LAN address")
    return str(ip)


class Ac:
    """The only code that talks to the AC: one connection, one lock, cached state, leftover-timer rule."""

    def __init__(self, host: str, state_file: Path, connect=hp.Client, clock=time.time,
                 history: history.History | None = None, on_session_end=None, alerts=None):
        self._connect, self._clock, self._file = connect, clock, state_file
        self.history, self.on_session_end, self.alerts = history, on_session_end, alerts
        self._lock = threading.RLock()
        saved = self._load()
        self.host: str = saved.get("host", host)
        self.app_timer_ends: float | None = saved.get("app_timer_ends")
        self.state: hp.State | None = None
        self.error: str | None = None
        self.note: str | None = None
        self.updated_at: float | None = None

    def _load(self) -> dict:
        try:
            return json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        data = {"host": self.host, "app_timer_ends": self.app_timer_ends}
        self._file.write_text(json.dumps(data), encoding="utf-8")

    def _call(self, fn):
        """Runs fn(client) on a fresh connection (like tools/he.py), retrying once."""
        for attempt in (1, 2):
            try:
                with self._connect(self.host) as client:
                    return fn(client)
            except (OSError, ValueError):
                if attempt == 2:
                    raise

    def _app_timer_active(self) -> bool:
        return self.app_timer_ends is not None and self._clock() < self.app_timer_ends + 120

    def _set_app_timer(self, minutes: int | None) -> None:
        self.app_timer_ends = self._clock() + minutes * 60 if minutes else None
        self._save()

    def _store(self, s: hp.State) -> hp.State:
        was_on = self.state is not None and self.state.power
        self.state, self.error, self.updated_at = s, None, self._clock()
        if self.history is not None:
            try:
                self.history.record(s.power, s.mode.name.lower(), s.setpoint, round(s.indoor, 1))
            except Exception as exc:  # statistics must never break AC control
                print(f"acweb: history: {exc}", flush=True)
        if was_on and not s.power and self.on_session_end is not None:
            threading.Thread(target=self.on_session_end, daemon=True).start()
        return s

    def refresh(self) -> None:
        with self._lock:
            previous = self.state
            try:
                s = self._store(self._call(lambda c: c.status()))
                if not s.power and self.app_timer_ends is not None:
                    self._set_app_timer(None)
                if hp.should_clear_timer(previous, s, self._app_timer_active()):
                    self._set_app_timer(None)
                    s = self._update(lambda x: x.clear_timers())
                    self.note = time.strftime("Cleared a leftover timer at %H:%M:%S")
            except (OSError, ValueError) as exc:
                self.error = f"Cannot reach AC at {self.host}: {exc}"
                return
        if self.alerts is not None:
            try:
                self.alerts.check(s.power, s.mode.name.lower(), s.setpoint, round(s.indoor, 1), s.off_timer)
            except Exception as exc:  # alerts must never break AC control
                print(f"acweb: alerts: {exc}", flush=True)

    def action(self, name: str) -> str:
        """Button actions from Telegram (via /local/action). Returns the answer text."""
        if name == "off":
            self.change({"power": False})
            return "AC turned off."
        if name in ("up", "down"):
            with self._lock:
                current = self.state.setpoint if self.state else None
            if current is None:
                raise ValueError("AC state unknown")
            target = max(16, min(30, current + (1 if name == "up" else -1)))
            self.change({"setpoint": target})
            return f"Set temperature: {target} °C."
        if name == "timer":
            self.set_timer(120)
            return "The AC turns off in 2 h."
        if name in ("mute", "unmute"):
            if self.alerts is None:
                raise ValueError("alerts are off")
            until = self.alerts.mute(24 if name == "mute" else 0)
            return time.strftime("Alerts muted until %d.%m %H:%M.", time.localtime(until)) if until \
                else "Alerts are on again."
        raise ValueError(f"unknown action {name!r}")

    def _update(self, change) -> hp.State:
        """Read -> change -> send, like AcClient.UpdateAsync. Never builds a frame from scratch."""
        def run(c):
            s = c.status()
            change(s)
            return c.send(s)
        return self._store(self._call(run))

    def change(self, fields: dict) -> None:
        with self._lock:
            apply_change(hp.State(), fields)  # validate first, without touching the AC
            self._update(lambda s: apply_change(s, fields))
            if fields.get("power") is True:
                self._set_app_timer(None)
            self.note = None

    def set_timer(self, minutes: object) -> None:
        if minutes is not None and (not isinstance(minutes, int) or isinstance(minutes, bool)
                                    or not 1 <= minutes <= 1440):
            raise ValueError("timer must be 1..1440 minutes")
        with self._lock:
            s = self._update(lambda x: x.set_off_timer(minutes))
            self._set_app_timer(minutes if s.off_timer else None)

    def set_host(self, host: object) -> None:
        host = parse_host(host)
        with self._lock:
            self.host, self.state = host, None
            self._save()
        self.refresh()

    def snapshot(self) -> dict:
        with self._lock:
            return {"host": self.host, "connected": self.state is not None and self.error is None,
                    "updated_at": self.updated_at, "error": self.error, "note": self.note,
                    "state": state_json(self.state) if self.state else None}

    def poll_forever(self) -> None:
        while True:
            self.refresh()
            time.sleep(POLL_SECONDS)


# ---------- HTTP ----------

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def make_handler(ac: Ac, auth: Auth, discover=hp.discover, local_key: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "acweb"
        sys_version = ""

        def log_message(self, fmt, *args):  # request line only: no cookies, no bodies
            print(f"acweb: {self.address_string()} {fmt % args}", flush=True)

        def _send(self, status: int, body: bytes = b"", ctype: str = "application/json", headers=()):
            self.send_response(status)
            for k, v in {**SECURITY_HEADERS, **dict(headers)}.items():
                self.send_header(k, v)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data, headers=()):
            self._send(status, json.dumps(data).encode(), headers=headers)

        def _token(self) -> str | None:
            morsel = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
            return morsel.value if morsel else None

        def _body(self) -> dict | None:
            """JSON body of a POST. Requiring application/json blocks cross-site form posts (CSRF):
            a browser must preflight it, and this server never allows cross-origin requests."""
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                self._json(415, {"error": "Content-Type must be application/json"})
                return None
            length = int(self.headers.get("Content-Length") or 0)
            if length > 4096:
                self._json(413, {"error": "body too large"})
                return None
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                data = None
            if not isinstance(data, dict):
                self._json(400, {"error": "body must be a JSON object"})
                return None
            return data

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path in FILES:
                name, ctype = FILES[path]
                return self._send(200, (STATIC / name).read_bytes(), ctype)
            if path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            if path == "/api/state":
                if not auth.valid(self._token()):
                    return self._json(401, {"error": "login required"})
                return self._json(200, ac.snapshot())
            if path in ("/api/stats", "/api/chart.png"):
                if not auth.valid(self._token()):
                    return self._json(401, {"error": "login required"})
                if ac.history is None:
                    return self._json(404, {"error": "no history"})
                rng = parse_qs(url.query).get("range", ["session"])[0]
                if rng not in report.RANGES:
                    return self._json(400, {"error": f"range must be one of {list(report.RANGES)}"})
                r = report.build(ac.history, rng)
                if path == "/api/chart.png":
                    return self._send(200, r["png"], "image/png")
                return self._json(200, {k: v for k, v in r.items() if k != "png"})
            self._json(404, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0]
            body = self._body()
            if body is None:
                return
            if path == "/local/action":
                # Only programs on this phone can read the key file. Requests through the tunnel carry CF headers.
                key = self.headers.get("X-Local-Key", "")
                if local_key is None or "CF-Connecting-IP" in self.headers \
                        or not hmac.compare_digest(key.encode(), local_key.encode()):
                    return self._json(403, {"error": "forbidden"})
                try:
                    action = str(body.get("action", ""))
                    if action == "set":  # the Telegram panel: same allow-list as /api/set
                        if not isinstance(body.get("fields"), dict):
                            raise ValueError("fields must be an object")
                        ac.change(body["fields"])
                    elif action == "settimer":
                        ac.set_timer(body.get("minutes"))
                    elif action != "state":
                        return self._json(200, {"text": ac.action(action)})
                    return self._json(200, ac.snapshot())
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                except OSError as exc:
                    return self._json(502, {"error": f"AC did not answer: {exc}"})
            if path == "/login":
                token = auth.login(str(body.get("password", "")))
                if not token:  # the page is public: keep a trail of failed logins (IP from Cloudflare)
                    print(f"acweb: failed login from {self.headers.get('CF-Connecting-IP', '?')}"
                          f"{' (locked out)' if token is False else ''}", flush=True)
                if token is False:
                    return self._json(429, {"error": "Too many wrong passwords. Try again in 15 minutes."})
                if token is None:
                    return self._json(401, {"error": "Wrong password"})
                cookie = f"{COOKIE}={token}; Max-Age={SESSION_SECONDS}; Path=/; HttpOnly; Secure; SameSite=Strict"
                return self._json(200, {"ok": True}, headers=[("Set-Cookie", cookie)])
            if not auth.valid(self._token()):
                return self._json(401, {"error": "login required"})
            try:
                if path == "/logout":
                    auth.logout(self._token())
                    expired = f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict"
                    return self._json(200, {"ok": True}, headers=[("Set-Cookie", expired)])
                if path == "/api/set":
                    ac.change(body)
                elif path == "/api/timer":
                    ac.set_timer(body.get("minutes"))
                elif path == "/api/host":
                    ac.set_host(body.get("host"))
                elif path == "/api/discover":
                    devices = discover(4.0)
                    return self._json(200, [{"ip": d["ip"], "mac": d["mac"]} for d in devices])
                else:
                    return self._json(404, {"error": "not found"})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            except OSError as exc:
                return self._json(502, {"error": f"AC did not answer: {exc}"})
            self._json(200, ac.snapshot())

    return Handler


MIN_REPORT_SECONDS = 120  # don't report very short on/off tests


def make_sender(data_dir: Path, localbot: Path):
    """send(text, png, buttons): one Telegram message via LocalServerBot, in the background."""
    lock = threading.Lock()

    def run(text: str, png: bytes | None, buttons) -> None:
        if not localbot.exists():
            return
        try:
            with lock:  # one message at a time keeps the order and reuses one picture file
                cmd = [sys.executable, str(localbot), "notify"]
                if png:
                    path = data_dir / "report-auto.png"
                    path.write_bytes(png)
                    cmd += ["--photo", str(path)]
                if buttons:
                    cmd += ["--buttons", json.dumps(buttons)]
                subprocess.run(cmd + [text], timeout=120, check=False)
        except Exception as exc:
            print(f"acweb: telegram message failed: {exc}", flush=True)

    def send(text: str, png: bytes | None = None, buttons=None) -> None:
        threading.Thread(target=run, args=(text, png, buttons), daemon=True).start()
    return send


def session_notifier(h: history.History, send):
    """Called when the AC turns off: sends the session chart and summary to Telegram."""
    def notify() -> None:
        try:
            r = report.build(h, "session")
            if r["sessions"] and r["sessions"][-1]["seconds"] >= MIN_REPORT_SECONDS:
                send("AC turned off\n" + r["text"], r["png"])
        except Exception as exc:
            print(f"acweb: session report failed: {exc}", flush=True)
    return notify


def local_key_file(data_dir: Path) -> str:
    """Secret for /local/action, readable only by this Termux user (the bot runs as the same user)."""
    path = data_dir / "local.key"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    os.chmod(path, 0o600)
    return path.read_text(encoding="utf-8").strip()


def load_env(path: Path) -> dict[str, str]:
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip().strip("\"'")
    return env


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="HomeEasy Web")
    p.add_argument("command", nargs="?", choices=["run", "hash"], default="run")
    p.add_argument("--bind", default="127.0.0.1", help="keep 127.0.0.1: only cloudflared on this phone may connect")
    p.add_argument("--port", type=int, default=8088)
    a = p.parse_args(argv)

    if a.command == "hash":
        pw = getpass.getpass("New password: ")
        if len(pw) < 12:
            print("Use at least 12 characters.", file=sys.stderr)
            return 1
        if pw != getpass.getpass("Repeat: "):
            print("Passwords differ.", file=sys.stderr)
            return 1
        print(f"ACWEB_PASSWORD_HASH={hash_password(pw)}")
        return 0

    data_dir = Path(os.environ.get("ACWEB_DIR", Path.home() / "homeeasy-web"))
    env = {**load_env(data_dir / ".env"), **os.environ}
    if not env.get("ACWEB_PASSWORD_HASH", "").startswith("pbkdf2_sha256$"):
        print(f"acweb: set ACWEB_PASSWORD_HASH in {data_dir / '.env'} (python web/server.py hash)", file=sys.stderr)
        return 2
    hist = history.History(data_dir / "history.db")
    localbot = Path(env.get("ACWEB_LOCALBOT", Path.home() / "localbot" / "localbot.py"))
    send = make_sender(data_dir, localbot)
    enabled = [x for x in env.get("ACWEB_ALERTS", ",".join(alerts.ALL)).replace(" ", "").split(",") if x]
    ac = Ac(env.get("ACWEB_AC_HOST", "192.168.0.5"), data_dir / "state.json", history=hist,
            on_session_end=session_notifier(hist, send),
            alerts=alerts.Alerts(hist, data_dir / "alerts.json", send, enabled=enabled))
    threading.Thread(target=ac.poll_forever, daemon=True).start()
    handler = make_handler(ac, Auth(env["ACWEB_PASSWORD_HASH"]), local_key=local_key_file(data_dir))
    server = ThreadingHTTPServer((a.bind, a.port), handler)
    print(f"acweb: listening on http://{a.bind}:{a.port}, AC {ac.host}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
