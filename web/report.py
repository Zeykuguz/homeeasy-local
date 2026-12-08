"""AC report: chart PNG + text, for the web page and the Telegram bot.

  python web/report.py [session|day|week]   writes the PNG and prints {"text": ..., "photo": path} as JSON
                                            (the LocalServerBot /ac command runs this; see web/termux/ac-report.sh)
  python web/report.py off|up|down|timer|mute|unmute
                                            asks the running web server to do it (Telegram buttons, `/ac off`)
Ranges: session = the running or last AC session (with 30 min around it), day = last 24 h, week = last 7 days.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chart  # noqa: E402
import history  # noqa: E402

RANGES = ("session", "day", "week")
MARGIN = 1800


def fmt_duration(seconds: float) -> str:
    m = round(seconds / 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def fmt_time(ts: float, with_date: bool = True) -> str:
    return time.strftime("%d.%m %H:%M" if with_date else "%H:%M", time.localtime(ts))


def window(h: history.History, rng: str, now: float | None = None) -> tuple[float, float, history.Session | None]:
    now = now or time.time()
    if rng == "day":
        return now - 86400, now, None
    if rng == "week":
        return now - 7 * 86400, now, None
    s = h.last_session()
    if s is None:
        return now - 86400, now, None
    return s.start - MARGIN, (now if s.ongoing else min(now, s.end + MARGIN)), s


def session_lines(s: history.Session) -> list[str]:
    d = s.to_json()
    end = "now (still on)" if s.ongoing else fmt_time(s.end, with_date=False)
    lines = [f"{fmt_time(s.start)} – {end}  ·  {fmt_duration(s.seconds)}  ·  {s.mode}",
             f"Set: {s.setpoint_start} °C → {s.setpoint_end} °C"
             + (f" ({s.setpoint_changes} change{'s' if s.setpoint_changes > 1 else ''})"
                if s.setpoint_changes else ""),
             f"Room: {s.room_start:.1f} °C at start → {s.room_end:.1f} °C {'now' if s.ongoing else 'at off'}"
             f"  (min {s.room_min:.1f}, max {s.room_max:.1f}, avg {s.room_avg:.1f})"]
    if s.minutes_to_setpoint is not None:
        lines.append(f"Reached the set temperature after {fmt_duration(s.minutes_to_setpoint * 60)}")
    elif s.mode in ("heat", "cool"):
        lines.append("Did not reach the set temperature")
    if d["rate_per_hour"] is not None:
        lines.append(f"Room changed {d['rate_per_hour']:+.1f} °C per hour")
    return lines


def build(h: history.History, rng: str, now: float | None = None) -> dict:
    """Everything the page and the bot show for one range."""
    start, end, focus = window(h, rng, now)
    samples = h.samples(start, end)
    sessions = h.sessions(start, end)
    total = history.summary(sessions, samples, start, end)
    if rng == "session":
        title = "AC session" if focus else "No AC session in the last 30 days"
        sessions = [focus] if focus else []
    else:
        title = "Last 24 hours" if rng == "day" else "Last 7 days"
    lines = [title]
    if rng != "session":
        lines.append(f"AC on {fmt_duration(total['seconds_on'])} in {total['sessions']} session(s)")
        if total["room_min"] is not None:
            lines.append(f"Room {total['room_min']:.1f}–{total['room_max']:.1f} °C, avg {total['room_avg']:.1f} °C")
    for s in sessions[-5:] if rng != "session" else sessions:
        lines.append("")
        lines.extend(session_lines(s))
    if rng != "session" and len(sessions) > 5:
        lines.append(f"(+{len(sessions) - 5} earlier sessions on the web page)")
    return {"range": rng, "title": title, "summary": total, "sessions": [s.to_json() for s in sessions],
            "text": "\n".join(lines), "png": chart.render(samples, sessions, start, end)}


ACTIONS = ("off", "up", "down", "timer", "mute", "unmute")


def local_action(data_dir: Path, action: str, port: int = 8088) -> str:
    """Asks the running web server to change the AC (Telegram buttons and `/ac off` etc.)."""
    import urllib.error
    import urllib.request
    key = (data_dir / "local.key").read_text(encoding="utf-8").strip()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/local/action", json.dumps({"action": action}).encode(),
                                 {"Content-Type": "application/json", "X-Local-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)["text"]
    except urllib.error.HTTPError as exc:
        return f"Failed: {json.load(exc).get('error', exc.code)}"
    except OSError as exc:
        return f"Web server not reachable: {exc}"


def main(argv: list[str]) -> int:
    data_dir = Path(os.environ.get("ACWEB_DIR", Path.home() / "homeeasy-web"))
    if argv and argv[0] in ACTIONS:
        print(local_action(data_dir, argv[0]))
        return 0
    rng = argv[0] if argv and argv[0] in RANGES else "session"
    r = build(history.History(data_dir / "history.db"), rng)
    out = data_dir / f"report-{rng}.png"
    out.write_bytes(r["png"])
    print(json.dumps({"text": r["text"][:1000], "photo": str(out)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
