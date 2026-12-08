"""Telegram control panel for LocalServerBot: the web page's Control tab as one message with buttons.

  /ac              (or /ac menu) the panel
  /ac m <token>    a button tap: change the AC, then the bot edits the same message ("edit": true)
  /ac off|up|down|timer|mute|unmute   the alert buttons (see alerts.py)

All changes go to the running web server (POST /local/action with ~/homeeasy-web/local.key), so they pass the
same allow-list as the web page. Button data is "ac m <token>": the bot allows at most 20 chars of a-z0-9_-.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

MODES = ["auto", "cool", "dry", "fan", "heat"]
MODE_ICON = {"auto": "♻️", "cool": "❄️", "dry": "💧", "fan": "🌀", "heat": "🔥"}
FANS = ["auto", "1", "2", "3", "4", "5", "6", "quiet", "turbo"]
VSWING = {0: "Stop", 1: "Swing", 2: "Top", 3: "Top center", 4: "Center", 5: "Bottom center", 6: "Bottom"}
HSWING = {0: "Stop", 1: "Swing", 2: "Left", 3: "Left center", 4: "Center", 5: "Right center", 6: "Right",
          12: "Left-right", 13: "Swing wide"}
FLAGS = {"eco": "Eco", "sleep": "Sleep", "health": "Health", "aux": "Aux/Dry"}
TIMERS = [15, 30, 45, 60, 90, 120, 180, 240, 360, 480]
ACTIONS = ("off", "up", "down", "timer", "mute", "unmute")


def local_call(data_dir: Path, payload: dict, port: int = 8088) -> dict:
    """POST /local/action on the web server. Returns its JSON, or {"error": ...}."""
    key = (data_dir / "local.key").read_text(encoding="utf-8").strip()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/local/action", json.dumps(payload).encode(),
                                 {"Content-Type": "application/json", "X-Local-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return {"error": json.load(exc).get("error", exc.code)}
        except ValueError:
            return {"error": f"HTTP {exc.code}"}
    except OSError as exc:
        return {"error": f"web server not reachable: {exc}"}


def b(label: str, token: str) -> list[str]:
    return [label, f"ac m {token}"]


def mark(on: bool) -> str:
    return "✅" if on else "▫️"


def fmt_minutes(m: int) -> str:
    return f"{m} min" if m < 60 else f"{m // 60} h" + (f" {m % 60} min" if m % 60 else "")


def panel(snap: dict, page: str = "main", note: str = "") -> dict:
    """Text + button rows for one page of the panel."""
    s = snap.get("state")
    if not s:
        return {"text": f"AC not reachable ({snap.get('host', '?')}): {snap.get('error') or 'no data yet'}",
                "buttons": [[b("🔄 Retry", "main")]], "edit": True}
    timer = s["off_timer"]
    lines = [f"{'🟢' if s['power'] else '⚪'} AC {'ON' if s['power'] else 'OFF'} · {MODE_ICON[s['mode']]} {s['mode']}"
             f" · set {s['setpoint']} °C",
             f"🌡 Room {s['indoor']:.1f} °C · fan {s['fan']} · light {'on' if s['display'] else 'off'}",
             f"↕ {VSWING.get(s['vswing'], s['vswing'])} · ↔ {HSWING.get(s['hswing'], s['hswing'])}",
             " · ".join(f"{name} {'on' if s[k] else 'off'}" for k, name in FLAGS.items()),
             f"⏲ Off timer: {'in ' + fmt_minutes(timer['minutes']) if timer['enabled'] else 'not set'}"]
    if snap.get("error"):
        lines.append(f"⚠️ {snap['error']}")
    if note:
        lines.append(note)
    back = [b("« Back", "main")]
    if page == "mode":
        rows = [[b(f"{'● ' if s['mode'] == m else ''}{MODE_ICON[m]} {m}", f"mode-{m}") for m in MODES[:3]],
                [b(f"{'● ' if s['mode'] == m else ''}{MODE_ICON[m]} {m}", f"mode-{m}") for m in MODES[3:]], back]
    elif page == "fan":
        opts = [b(f"{'● ' if s['fan'] == f else ''}{f}", f"fan-{f}") for f in FANS]
        rows = [opts[:3], opts[3:6], opts[6:], back]
    elif page in ("vs", "hs"):
        names, cur = (VSWING, s["vswing"]) if page == "vs" else (HSWING, s["hswing"])
        opts = [b(f"{'● ' if cur == v else ''}{n}", f"{page}-{v}") for v, n in names.items()]
        rows = [opts[i:i + 3] for i in range(0, len(opts), 3)] + [back]
    elif page == "timer":
        opts = [b(fmt_minutes(m), f"tm-{m}") for m in TIMERS]
        rows = [opts[i:i + 5] for i in range(0, len(opts), 5)] + [[b("✖ Cancel timer", "tm-0")], back]
    elif page == "stats":
        rows = [[["Last session", "ac session"], ["24 hours", "ac day"], ["7 days", "ac week"]], back]
    else:
        page = "main"
        sp = s["setpoint"]
        rows = [[b("⏻ Turn off" if s["power"] else "⏻ Turn on", f"pw-{0 if s['power'] else 1}"),
                 b(f"💡 Light {'off' if s['display'] else 'on'}", f"light-{0 if s['display'] else 1}")],
                [b("−", f"t-{max(16, sp - 1)}"), b(f"{sp} °C", "main"), b("+", f"t-{min(30, sp + 1)}")],
                [b(f"Mode: {s['mode']}", "pg-mode"), b(f"Fan: {s['fan']}", "pg-fan")],
                [b(f"↕ {VSWING.get(s['vswing'], '?')}", "pg-vs"), b(f"↔ {HSWING.get(s['hswing'], '?')}", "pg-hs")],
                [b(f"{mark(s[k])} {name}", f"{k}-{0 if s[k] else 1}") for k, name in FLAGS.items()],
                [b("⏲ Timer", "pg-timer"), b("📊 Statistics", "pg-stats"), b("🔄", "main")]]
    return {"text": "\n".join(lines), "buttons": rows, "edit": True}


def parse(token: str) -> tuple[dict | None, str]:
    """Button token -> (request for the web server or None, page to show). Raises ValueError on bad tokens."""
    name, _, value = token.partition("-")
    if token in ("main", "menu", ""):
        return None, "main"
    if name == "pg" and value in ("mode", "fan", "vs", "hs", "timer", "stats"):
        return None, value
    if name in ("pw", "light", *FLAGS) and value in ("0", "1"):
        field = {"pw": "power", "light": "display"}.get(name, name)
        return {"action": "set", "fields": {field: value == "1"}}, "main"
    if name == "t" and value.isdigit():
        return {"action": "set", "fields": {"setpoint": int(value)}}, "main"
    if name == "mode" and value in MODES:
        return {"action": "set", "fields": {"mode": value}}, "main"
    if name == "fan" and value in FANS:
        return {"action": "set", "fields": {"fan": value}}, "main"
    if name in ("vs", "hs") and value.isdigit():
        return {"action": "set", "fields": {f"{name[0]}swing": int(value)}}, "main"
    if name == "tm" and value.isdigit():
        return {"action": "settimer", "minutes": int(value) or None}, "main"
    raise ValueError(f"unknown button {token!r}")


def handle(data_dir: Path, args: list[str], port: int = 8088) -> dict | str:
    if args and args[0] in ACTIONS:
        r = local_call(data_dir, {"action": args[0]}, port)
        return r.get("text") or f"Failed: {r.get('error')}"
    token = args[1] if args[:1] == ["m"] and len(args) > 1 else "main"
    try:
        request, page = parse(token)
    except ValueError as exc:
        return str(exc)
    r = local_call(data_dir, request or {"action": "state"}, port)
    if "error" in r and "state" not in r:
        snap = local_call(data_dir, {"action": "state"}, port)
        return panel(snap, page, f"⚠️ {r['error']}") if "state" in snap else f"Failed: {r['error']}"
    out = panel(r, page)
    if args[:1] != ["m"]:
        out.pop("edit")   # typed /ac: a new message
    return out
