"""Money-saving alerts for the AC, sent through LocalServerBot. Few messages by design:

- window:  heating and the room falls >= 1.5 °C within 10 min and is now >= 1 °C below the setpoint
           (cooling: rises and is above it). Above the setpoint an inverter AC idles, so falling is normal.
- long:    the AC has been on for 3 h and no off timer is set; repeats every 2 h while that stays true
- night:   the AC is still on at 01:00-06:00 with no off timer
- weekly:  Monday from 09:00, a summary of last week compared with the week before (with the week chart)

Window is sent at most once per AC session, night once per night. What was sent is kept in alerts.json,
so restarts and deploys don't repeat messages. From 23:00 to 08:00 only the "forgotten AC" alerts (long,
night) are sent. `/ac mute` (24 h) silences window/long/night; the weekly summary still comes.
"""
from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path

import chart
import history
import report

WINDOW_DROP, WINDOW_SECONDS = 1.5, 600
WINDOW_PAST_SETPOINT = 1.0   # °C on the wrong side of the setpoint
LONG_SECONDS, LONG_REPEAT = 3 * 3600, 2 * 3600
NIGHT_HOURS = range(1, 6)
QUIET_HOURS = (23, 8)                 # [23:00, 08:00)
WEEKLY_WEEKDAY, WEEKLY_HOUR = 0, 9    # Monday 09:00
ALL = ("window", "long", "night", "weekly")

OFF = ["Turn off", "ac off"]
DOWN = ["−1 °C", "ac down"]
UP = ["+1 °C", "ac up"]
TIMER = ["Off in 2 h", "ac timer"]
IGNORE = ["Ignore", "ignore"]


class Alerts:
    def __init__(self, h: history.History, state_file: Path, send, clock=time.time, enabled=ALL):
        """send(text, png: bytes | None, buttons: list | None) delivers one message (see server.make_sender)."""
        self.history, self._file, self._send, self._clock = h, state_file, send, clock
        self.enabled = set(enabled)
        self._data = self._load()
        self._recent: deque[tuple[float, float]] = deque()   # (ts, indoor) of the running session
        self._session_start: float | None = None
        self._was_on: bool | None = None

    # ---------- state ----------

    def _load(self) -> dict:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {"sent": dict(data.get("sent", {})), "weekly": data.get("weekly", ""),
                        "mute_until": float(data.get("mute_until", 0))}
        except (OSError, ValueError):
            pass
        return {"sent": {}, "weekly": "", "mute_until": 0.0}

    def _save(self) -> None:
        now = self._clock()
        self._data["sent"] = {k: v for k, v in self._data["sent"].items() if now - v < 14 * 86400}
        self._file.write_text(json.dumps(self._data), encoding="utf-8")

    def mute(self, hours: float) -> float:
        self._data["mute_until"] = self._clock() + hours * 3600 if hours > 0 else 0.0
        self._save()
        return self._data["mute_until"]

    @property
    def muted(self) -> bool:
        return self._clock() < self._data["mute_until"]

    def _once(self, key: str, text: str, buttons=None, png: bytes | None = None,
              repeat: float | None = None) -> None:
        """Send once per key, or again every `repeat` seconds."""
        last = self._data["sent"].get(key)
        if last is not None and (repeat is None or self._clock() - last < repeat):
            return
        self._data["sent"][key] = self._clock()
        self._save()
        self._send(text, png, buttons)

    # ---------- checks, called on every poll ----------

    def check(self, power: bool, mode: str, setpoint: int, indoor: float, off_timer: bool) -> None:
        now = self._clock()
        local = time.localtime(now)
        if power and not self._was_on:
            # Started now, or the server (re)started during a session: take the real start from the history.
            last = self.history.last_session() if self._was_on is None else None
            self._session_start = last.start if last and last.ongoing else now
            self._recent.clear()
        if not power:
            self._session_start = None
            self._recent.clear()
        self._was_on = power

        if power and not self.muted:
            self._check_window(now, local, mode, setpoint, indoor)
            self._check_long(now, mode, setpoint, indoor, off_timer)
            self._check_night(local, off_timer)
        self._check_weekly(now, local)

    def _check_window(self, now: float, local: time.struct_time, mode: str, setpoint: int, indoor: float) -> None:
        self._recent.append((now, indoor))
        while self._recent and now - self._recent[0][0] > WINDOW_SECONDS:
            self._recent.popleft()
        if "window" not in self.enabled or _quiet(local) or mode not in ("heat", "cool"):
            return
        # The AC only works against the room on the far side of the setpoint; elsewhere it idles (inverter).
        if (indoor - setpoint if mode == "heat" else setpoint - indoor) > -WINDOW_PAST_SETPOINT:
            return
        temps = [t for _, t in self._recent]
        change = (max(temps) - indoor) if mode == "heat" else (indoor - min(temps))
        if change >= WINDOW_DROP:
            start = max(temps) if mode == "heat" else min(temps)
            verb = "fell" if mode == "heat" else "rose"
            self._once(f"window:{self._session_start}",
                       f"Window open? The room {verb} from {start:.1f} to {indoor:.1f} °C in "
                       f"{WINDOW_SECONDS // 60} min while {'heating' if mode == 'heat' else 'cooling'} "
                       f"(set {setpoint} °C).", [OFF, IGNORE])

    def _check_long(self, now: float, mode: str, setpoint: int, indoor: float, off_timer: bool) -> None:
        if "long" not in self.enabled or self._session_start is None or off_timer:  # a timer: end already planned
            return
        if now - self._session_start >= LONG_SECONDS:
            self._once(f"long:{self._session_start}",
                       f"The AC has been on for {report.fmt_duration(now - self._session_start)} "
                       f"({mode}, set {setpoint} °C, room {indoor:.1f} °C). Still needed?",
                       [OFF, DOWN if mode == "heat" else UP, IGNORE], repeat=LONG_REPEAT)

    def _check_night(self, local: time.struct_time, off_timer: bool) -> None:
        if "night" not in self.enabled or local.tm_hour not in NIGHT_HOURS or off_timer:
            return
        self._once(f"night:{time.strftime('%Y-%m-%d', local)}",
                   f"The AC is still on at {time.strftime('%H:%M', local)} and has no off timer.",
                   [OFF, TIMER, IGNORE])

    def _check_weekly(self, now: float, local: time.struct_time) -> None:
        if "weekly" not in self.enabled:
            return
        if local.tm_wday == WEEKLY_WEEKDAY and local.tm_hour < WEEKLY_HOUR:
            return
        start, end = week_bounds(now)            # last full Monday-Sunday week
        key = time.strftime("%G-W%V", time.localtime(start))
        if self._data["weekly"] == key:
            return
        self._data["weekly"] = key
        self._save()
        text, png = weekly_report(self.history, start, end)
        if text:
            self._send(text, png, None)


def _quiet(local: time.struct_time) -> bool:
    a, b = QUIET_HOURS
    return local.tm_hour >= a or local.tm_hour < b


def week_bounds(now: float) -> tuple[float, float]:
    """Start and end of the last full week (Monday 00:00 to Monday 00:00, local time) before `now`."""
    lt = time.localtime(now)
    this_monday = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday, 0, 0, 0, 0, 0, -1))
    lt = time.localtime(this_monday - 3600)   # a moment in the previous week (DST-safe)
    last_monday = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday, 0, 0, 0, 0, 0, -1))
    return last_monday, this_monday


def weekly_report(h: history.History, start: float, end: float) -> tuple[str, bytes | None]:
    sessions = h.sessions(start, end)
    samples = h.samples(start, end)
    if not samples:
        return "", None
    total = history.summary(sessions, samples, start, end)
    prev_start, _ = week_bounds(start + 3600)
    prev = history.summary(h.sessions(prev_start, start), h.samples(prev_start, start), prev_start, start)
    lines = [f"Week {time.strftime('%V', time.localtime(start))} "
             f"({time.strftime('%d.%m', time.localtime(start))}–{time.strftime('%d.%m', time.localtime(end - 1))})",
             f"AC on {report.fmt_duration(total['seconds_on'])} in {total['sessions']} session(s)"]
    if prev["seconds_on"]:
        diff = (total["seconds_on"] - prev["seconds_on"]) / prev["seconds_on"] * 100
        lines.append(f"Week before: {report.fmt_duration(prev['seconds_on'])} ({diff:+.0f} %)")
    on_samples = [s for s in samples if s.power]
    if on_samples:
        avg_set = sum(s.setpoint for s in on_samples) / len(on_samples)
        lines.append(f"Average set temperature while on: {avg_set:.1f} °C")
    if sessions:
        longest = max(sessions, key=lambda s: s.seconds)
        lines.append(f"Longest session: {report.fmt_duration(longest.seconds)} "
                     f"({time.strftime('%a %d.%m', time.localtime(longest.start))})")
    if total["room_min"] is not None:
        lines.append(f"Room {total['room_min']:.1f}–{total['room_max']:.1f} °C, avg {total['room_avg']:.1f} °C")
    return "\n".join(lines), chart.render(samples, sessions, start, end)
