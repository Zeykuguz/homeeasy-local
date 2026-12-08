"""AC history: one SQLite file of samples, and the statistics built from it. Standard library only.

A sample is written every minute, and at once when power, mode or setpoint changes, so session start and end
times are accurate to one poll (5 s). Sessions (AC on -> off) are derived from the samples when asked for.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

SAMPLE_SECONDS = 60
GAP_SECONDS = 300          # no sample for this long = unknown; an open session is closed at the last sample
KEEP_DAYS = 400


@dataclass
class Sample:
    ts: float
    power: bool
    mode: str
    setpoint: int
    indoor: float


@dataclass
class Session:
    start: float
    end: float
    ongoing: bool
    mode: str
    setpoint_start: int
    setpoint_end: int
    setpoint_changes: int
    room_start: float
    room_end: float
    room_min: float
    room_max: float
    room_avg: float
    minutes_to_setpoint: int | None   # until the room first reached the setpoint (heat/cool only)
    samples: list[Sample] = field(default_factory=list, repr=False)

    @property
    def seconds(self) -> float:
        return self.end - self.start

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("samples")
        d["seconds"] = round(self.seconds)
        d["rate_per_hour"] = (round((self.room_end - self.room_start) / (self.seconds / 3600), 1)
                              if self.seconds >= 600 else None)
        return d


class History:
    def __init__(self, path: Path, clock=time.time):
        self.path, self._clock = path, clock
        self._lock = threading.Lock()
        self._last: Sample | None = None
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS samples (ts REAL PRIMARY KEY, power INTEGER, mode TEXT,"
                       " setpoint INTEGER, indoor REAL)")
            db.execute("DELETE FROM samples WHERE ts < ?", (self._clock() - KEEP_DAYS * 86400,))

    @contextmanager
    def _db(self):
        """A connection that commits and is closed afterwards (sqlite3's own `with` only commits)."""
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, power: bool, mode: str, setpoint: int, indoor: float) -> bool:
        """Stores a sample if something changed or a minute passed. Returns True if it was stored."""
        now = self._clock()
        s = Sample(now, power, mode, setpoint, indoor)
        with self._lock:
            last = self._last
            if (last and now - last.ts < SAMPLE_SECONDS
                    and (last.power, last.mode, last.setpoint) == (power, mode, setpoint)):
                return False
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO samples VALUES (?, ?, ?, ?, ?)",
                           (now, int(power), mode, setpoint, indoor))
            self._last = s
            return True

    def samples(self, start: float, end: float) -> list[Sample]:
        with self._db() as db:
            rows = db.execute("SELECT ts, power, mode, setpoint, indoor FROM samples WHERE ts BETWEEN ? AND ?"
                              " ORDER BY ts", (start, end)).fetchall()
        return [Sample(ts, bool(p), m, sp, t) for ts, p, m, sp, t in rows]

    def sessions(self, start: float, end: float) -> list[Session]:
        """Sessions that overlap [start, end]. Looks back a day so a session that began earlier is complete."""
        return sessions_from(self.samples(start - 86400, end), self._clock(), start)

    def last_session(self) -> Session | None:
        """The running session, or the last finished one (searching back up to 30 days)."""
        now = self._clock()
        found = self.sessions(now - 30 * 86400, now)
        return found[-1] if found else None


def sessions_from(samples: list[Sample], now: float, not_before: float = 0) -> list[Session]:
    out: list[Session] = []
    run: list[Sample] = []
    prev: Sample | None = None
    for s in samples:
        if run and (s.ts - prev.ts > GAP_SECONDS):
            out.append(_session(run, prev.ts, ongoing=False))   # data gap: end at the last known sample
            run = []
        if s.power:
            run.append(s)
        elif run:  # the "off" sample gives the end time and the room temperature at off
            out.append(_session(run, s.ts, ongoing=False, off=s))
            run = []
        prev = s
    if run:
        ongoing = now - run[-1].ts <= GAP_SECONDS
        out.append(_session(run, now if ongoing else run[-1].ts, ongoing=ongoing))
    return [x for x in out if x.end >= not_before]


def _session(on: list[Sample], end: float, ongoing: bool, off: Sample | None = None) -> Session:
    rooms = [s.indoor for s in on] + ([off.indoor] if off else [])
    modes = [s.mode for s in on]
    mode = max(set(modes), key=modes.count)
    changes = sum(1 for a, b in zip(on, on[1:]) if a.setpoint != b.setpoint)
    reached = None
    for s in on:
        if (s.mode == "heat" and s.indoor >= s.setpoint) or (s.mode == "cool" and s.indoor <= s.setpoint):
            reached = round((s.ts - on[0].ts) / 60)
            break
    return Session(start=on[0].ts, end=end, ongoing=ongoing, mode=mode,
                   setpoint_start=on[0].setpoint, setpoint_end=on[-1].setpoint, setpoint_changes=changes,
                   room_start=on[0].indoor, room_end=rooms[-1], room_min=min(rooms), room_max=max(rooms),
                   room_avg=round(sum(rooms) / len(rooms), 1), minutes_to_setpoint=reached,
                   samples=on + ([off] if off else []))


def summary(sessions: list[Session], samples: list[Sample], start: float, end: float) -> dict:
    """Totals for a time range; session time is clipped to the range."""
    on = sum(max(0.0, min(s.end, end) - max(s.start, start)) for s in sessions)
    rooms = [s.indoor for s in samples]
    return {"start": start, "end": end, "seconds_on": round(on), "sessions": len(sessions),
            "room_min": min(rooms) if rooms else None, "room_max": max(rooms) if rooms else None,
            "room_avg": round(sum(rooms) / len(rooms), 1) if rooms else None}
