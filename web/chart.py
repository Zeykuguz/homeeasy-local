"""Draws the AC history chart as a PNG with the standard library only (zlib + struct), so the phone needs no
image packages. One renderer for the web page and the Telegram bot.

Shows room temperature (blue), setpoint while on (red) and the time the AC was on (shaded, by mode).
"""
from __future__ import annotations

import struct
import time
import zlib

from history import Sample, Session

W, H = 900, 420
LEFT, RIGHT, TOP, BOTTOM = 64, 20, 44, 44
BG, GRID, TEXT = (255, 255, 255), (228, 228, 228), (70, 70, 70)
ROOM, SET = (31, 119, 180), (214, 39, 40)
BANDS = {"heat": (255, 222, 190), "cool": (204, 226, 250)}
BAND_OTHER = (220, 238, 214)

# 5x7 bitmap font: only the characters the chart uses ("#" = pixel on).
FONT = {
    '0': ['.###.', '#...#', '#..##', '#.#.#', '##..#', '#...#', '.###.'],
    '1': ['..#..', '.##..', '..#..', '..#..', '..#..', '..#..', '.###.'],
    '2': ['.###.', '#...#', '....#', '...#.', '..#..', '.#...', '#####'],
    '3': ['#####', '...#.', '..#..', '...#.', '....#', '#...#', '.###.'],
    '4': ['...#.', '..##.', '.#.#.', '#..#.', '#####', '...#.', '...#.'],
    '5': ['#####', '#....', '####.', '....#', '....#', '#...#', '.###.'],
    '6': ['..##.', '.#...', '#....', '####.', '#...#', '#...#', '.###.'],
    '7': ['#####', '....#', '...#.', '..#..', '.#...', '.#...', '.#...'],
    '8': ['.###.', '#...#', '#...#', '.###.', '#...#', '#...#', '.###.'],
    '9': ['.###.', '#...#', '#...#', '.####', '....#', '...#.', '.##..'],
    ':': ['.....', '.##..', '.##..', '.....', '.##..', '.##..', '.....'],
    '.': ['.....', '.....', '.....', '.....', '.....', '.##..', '.##..'],
    '-': ['.....', '.....', '.....', '#####', '.....', '.....', '.....'],
    '°': ['.##..', '#..#.', '#..#.', '.##..', '.....', '.....', '.....'],
    ' ': ['.....', '.....', '.....', '.....', '.....', '.....', '.....'],
    'A': ['.###.', '#...#', '#...#', '#####', '#...#', '#...#', '#...#'],
    'C': ['.###.', '#...#', '#....', '#....', '#....', '#...#', '.###.'],
    'D': ['####.', '#...#', '#...#', '#...#', '#...#', '#...#', '####.'],
    'E': ['#####', '#....', '#....', '####.', '#....', '#....', '#####'],
    'M': ['#...#', '##.##', '#.#.#', '#.#.#', '#...#', '#...#', '#...#'],
    'N': ['#...#', '#...#', '##..#', '#.#.#', '#..##', '#...#', '#...#'],
    'O': ['.###.', '#...#', '#...#', '#...#', '#...#', '#...#', '.###.'],
    'R': ['####.', '#...#', '#...#', '####.', '#.#..', '#..#.', '#...#'],
    'S': ['.####', '#....', '#....', '.###.', '....#', '....#', '####.'],
    'T': ['#####', '..#..', '..#..', '..#..', '..#..', '..#..', '..#..'],
}


def _glyph(ch: str) -> list[str]:
    return FONT.get(ch, FONT[" "])


class Canvas:
    def __init__(self, w: int, h: int, bg=BG):
        self.w, self.h = w, h
        self.px = bytearray(bytes(bg) * (w * h))

    def dot(self, x: int, y: int, c) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.px[i:i + 3] = bytes(c)

    def rect(self, x0: int, y0: int, x1: int, y1: int, c) -> None:
        xa, xb = max(0, min(x0, x1)), min(self.w - 1, max(x0, x1))
        if xa > xb:
            return
        row = bytes(c) * (xb - xa + 1)  # one slice per row: much faster than pixel by pixel on the phone
        for y in range(max(0, min(y0, y1)), min(self.h, max(y0, y1) + 1)):
            i = (y * self.w + xa) * 3
            self.px[i:i + len(row)] = row

    def line(self, x0: int, y0: int, x1: int, y1: int, c, width: int = 1) -> None:
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err, r = dx + dy, width // 2
        while True:
            for oy in range(-r, width - r):
                for ox in range(-r, width - r):
                    self.dot(x0 + ox, y0 + oy, c)
            if x0 == x1 and y0 == y1:
                return
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def text(self, x: int, y: int, s: str, c=TEXT, scale: int = 2, anchor: str = "left") -> None:
        width = len(s) * 6 * scale - scale
        if anchor == "center":
            x -= width // 2
        elif anchor == "right":
            x -= width
        for ch in s.upper():
            for r, row in enumerate(_glyph(ch)):
                for col, bit in enumerate(row):
                    if bit == "#":
                        self.rect(x + col * scale, y + r * scale, x + col * scale + scale - 1,
                                  y + r * scale + scale - 1, c)
            x += 6 * scale

    def png(self) -> bytes:
        raw = b"".join(b"\x00" + bytes(self.px[y * self.w * 3:(y + 1) * self.w * 3]) for y in range(self.h))

        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _time_ticks(start: float, end: float) -> tuple[list[float], str]:
    span = end - start
    for step, fmt in ((1800, "%H:%M"), (3600, "%H:%M"), (3 * 3600, "%H:%M"), (6 * 3600, "%H:%M"),
                      (86400, "%d.%m")):
        if span / step <= 10:
            break
    lt = time.localtime(start)
    if step == 86400:
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    else:
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        t = midnight + ((start - midnight) // step + 1) * step
    ticks = []
    while t < end:
        ticks.append(t)
        t = (time.mktime(time.localtime(t + 86400 + 3600)[:3] + (0, 0, 0, 0, 0, -1)) if step == 86400
             else t + step)
    return ticks, fmt


def render(samples: list[Sample], sessions: list[Session], start: float, end: float) -> bytes:
    c = Canvas(W, H)
    x0, x1, y0, y1 = LEFT, W - RIGHT, TOP, H - BOTTOM
    temps = [s.indoor for s in samples] + [s.setpoint for s in samples if s.power]
    if not temps or end <= start:
        c.text(W // 2, H // 2 - 7, "NO DATA", anchor="center", scale=3)
        return c.png()
    lo, hi = int(min(temps)) - 1, int(max(temps)) + 2
    step = 1 if hi - lo <= 10 else 2 if hi - lo <= 20 else 5

    def x(t: float) -> int:
        return round(x0 + (t - start) / (end - start) * (x1 - x0))

    def y(v: float) -> int:
        return round(y1 - (v - lo) / (hi - lo) * (y1 - y0))

    for s in sessions:  # AC-on bands first, lines on top
        c.rect(x(max(s.start, start)), y0, x(min(s.end, end)), y1, BANDS.get(s.mode, BAND_OTHER))
    for v in range(lo, hi + 1, step):
        c.line(x0, y(v), x1, y(v), GRID)
        c.text(x0 - 8, y(v) - 7, f"{v}°", anchor="right")
    ticks, fmt = _time_ticks(start, end)
    for t in ticks:
        c.line(x(t), y0, x(t), y1, GRID)
        c.text(x(t), y1 + 10, time.strftime(fmt, time.localtime(t)), anchor="center")
    c.line(x0, y1, x1, y1, TEXT)
    c.line(x0, y0, x0, y1, TEXT)

    for a, b in zip(samples, samples[1:]):
        if b.ts - a.ts <= 300:
            c.line(x(a.ts), y(a.indoor), x(b.ts), y(b.indoor), ROOM, width=3)
            if a.power and b.power:  # setpoint as a step line, only while on
                c.line(x(a.ts), y(a.setpoint), x(b.ts), y(a.setpoint), SET, width=3)
                if b.setpoint != a.setpoint:
                    c.line(x(b.ts), y(a.setpoint), x(b.ts), y(b.setpoint), SET, width=3)

    lx = x0
    for label, color in (("ROOM", ROOM), ("SET", SET), ("AC ON", BANDS["heat"])):
        c.rect(lx, 14, lx + 16, 30, color)
        c.text(lx + 24, 15, label)
        lx += 24 + len(label) * 12 + 30
    return c.png()
