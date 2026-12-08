import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tools"))
import chart  # noqa: E402
import history  # noqa: E402
import report  # noqa: E402
import server  # noqa: E402
from test_web import HEAT21, FakeAc, HttpTests  # noqa: E402

T0 = 1_800_000_000.0


def s(minute: float, power: bool, setpoint: int = 22, indoor: float = 20.0, mode: str = "heat") -> history.Sample:
    return history.Sample(T0 + minute * 60, power, mode, setpoint, indoor)


class SessionTests(unittest.TestCase):
    def test_on_off_session_with_stats(self):
        # one sample per minute, like the real recording: on from minute 1 to 91, setpoint 22 -> 23 at minute 32
        samples = [s(0, False, indoor=19.0)]
        samples += [s(m, True, 22 if m < 32 else 23, round(min(19 + (m - 1) * 0.1, 23.5), 1)) for m in range(1, 91)]
        samples += [s(91, False, 23, 23.4), s(92, False, indoor=23.3)]
        [x] = history.sessions_from(samples, now=T0 + 200 * 60)
        self.assertEqual((x.start, x.end, x.ongoing), (T0 + 60, T0 + 91 * 60, False))
        self.assertEqual((x.setpoint_start, x.setpoint_end, x.setpoint_changes), (22, 23, 1))
        self.assertEqual((x.room_start, x.room_end), (19.0, 23.4))   # room at off comes from the "off" sample
        self.assertEqual(x.minutes_to_setpoint, 30)                     # 22.0 >= 22 after 30 minutes
        self.assertEqual(x.to_json()["rate_per_hour"], 2.9)            # +4.4 °C in 90 min

    def test_ongoing_and_gaps(self):
        [x] = history.sessions_from([s(0, True), s(1, True)], now=T0 + 2 * 60)
        self.assertTrue(x.ongoing)
        self.assertEqual(x.end, T0 + 2 * 60)
        # 20 minutes without samples: the session ends at the last sample, a new one starts after the gap
        a, b = history.sessions_from([s(0, True), s(1, True), s(21, True), s(22, False)], now=T0 + 3600)
        self.assertEqual((a.end, a.ongoing), (T0 + 60, False))
        self.assertEqual((b.start, b.end), (T0 + 21 * 60, T0 + 22 * 60))
        # stale data (no sample for a long time): not ongoing any more
        [c] = history.sessions_from([s(0, True)], now=T0 + 3600)
        self.assertFalse(c.ongoing)

    def test_cool_mode_and_never_reached(self):
        samples = [s(m, True, 24, 28.0 - m * 0.3, "cool") for m in range(0, 11)] + [s(11, False, 24, 25.0, "cool")]
        [x] = history.sessions_from(samples, now=T0 + 3600)
        self.assertIsNone(x.minutes_to_setpoint)
        self.assertIn("Did not reach", "\n".join(report.session_lines(x)))


class HistoryTests(unittest.TestCase):
    def test_record_every_minute_or_on_change(self):
        with tempfile.TemporaryDirectory() as d:
            now = [T0]
            h = history.History(Path(d) / "h.db", clock=lambda: now[0])
            self.assertTrue(h.record(True, "heat", 22, 20.0))
            now[0] += 5
            self.assertFalse(h.record(True, "heat", 22, 20.1))   # nothing important changed, < 1 min
            now[0] += 5
            self.assertTrue(h.record(True, "heat", 23, 20.1))    # setpoint changed: stored at once
            now[0] += 61
            self.assertTrue(h.record(True, "heat", 23, 20.3))    # a minute passed
            now[0] += 5
            self.assertTrue(h.record(False, "heat", 23, 20.3))   # turned off: stored at once
            self.assertEqual(len(h.samples(T0 - 1, now[0])), 4)
            last = h.last_session()
            self.assertEqual((last.start, last.end, last.setpoint_changes), (T0, now[0], 1))


class ReportAndChartTests(unittest.TestCase):
    def test_png_and_text(self):
        with tempfile.TemporaryDirectory() as d:
            now = [T0]
            h = history.History(Path(d) / "h.db", clock=lambda: now[0])
            for minute in range(0, 120):
                now[0] = T0 + minute * 60
                h.record(20 <= minute < 100, "heat", 22, 19 + minute / 40)
            for rng in report.RANGES:
                r = report.build(h, rng, now=now[0])
                self.assertTrue(r["png"].startswith(b"\x89PNG\r\n\x1a\n"), rng)
            r = report.build(h, "session", now=now[0])
            self.assertIn("1 h 20 min", r["text"])
            self.assertIn("Set: 22 °C → 22 °C", r["text"])
            self.assertIn("at off", r["text"])
            self.assertEqual(report.build(h, "day", now=now[0])["summary"]["seconds_on"], 80 * 60)

    def test_empty_history(self):
        with tempfile.TemporaryDirectory() as d:
            h = history.History(Path(d) / "h.db")
            r = report.build(h, "session")
            self.assertIn("No AC session", r["text"])
            self.assertTrue(r["png"].startswith(b"\x89PNG"))

    def test_font_glyphs_are_5x7(self):
        for ch, rows in chart.FONT.items():
            self.assertEqual((len(rows), {len(r) for r in rows}), (7, {5}), ch)

    def test_cli_prints_json_for_the_bot(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"ACWEB_DIR": d}), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(report.main(["day"]), 0)
            data = json.loads("".join(c.args[0] for c in out.write.call_args_list))
            self.assertTrue(Path(data["photo"]).read_bytes().startswith(b"\x89PNG"))


class AcRecordingTests(unittest.TestCase):
    def test_records_and_reports_when_turned_off(self):
        with tempfile.TemporaryDirectory() as d:
            fake = FakeAc(HEAT21)  # AC on
            h = history.History(Path(d) / "h.db")
            ended = []
            ac = server.Ac("192.168.0.5", Path(d) / "state.json", connect=fake.connect, history=h,
                           on_session_end=lambda: ended.append(True))
            ac.refresh()
            ac.change({"power": False})  # turned off from the web: still detected
            for _ in range(50):
                if ended:
                    break
                import time
                time.sleep(0.02)
            self.assertEqual(ended, [True])
            self.assertEqual([x.power for x in h.samples(0, 4e9)], [True, False])


class StatsHttpTests(HttpTests):
    """The stats endpoints need a login like the rest of the API."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ac.history = history.History(Path(cls.tmp.name) / "h.db")
        cls.ac.refresh()

    def test_stats_endpoints(self):
        self.assertEqual(self.request("GET", "/api/stats?range=day")[0].status, 401)
        self.assertEqual(self.request("GET", "/api/chart.png")[0].status, 401)
        cookie = self.login()
        res, body = self.request("GET", "/api/stats?range=day", cookie=cookie)
        self.assertEqual(res.status, 200)
        self.assertIn("Last 24 hours", json.loads(body)["text"])
        res, body = self.request("GET", "/api/chart.png?range=week", cookie=cookie)
        self.assertEqual((res.status, res.getheader("Content-Type").split(";")[0]), (200, "image/png"))
        self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertEqual(self.request("GET", "/api/stats?range=year", cookie=cookie)[0].status, 400)


if __name__ == "__main__":
    unittest.main()
