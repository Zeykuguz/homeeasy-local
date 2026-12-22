import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tools"))
import alerts  # noqa: E402
import history  # noqa: E402
import server  # noqa: E402
import tgmenu  # noqa: E402
from test_web import HEAT21, FakeAc  # noqa: E402


def local(y, mo, d, h, mi=0) -> float:
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


TUE_14 = local(2026, 12, 8, 14)   # a Tuesday afternoon (not quiet hours)


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [TUE_14]
        self.h = history.History(Path(self.tmp.name) / "h.db", clock=lambda: self.now[0])
        self.sent = []
        self.a = self.make()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        return alerts.Alerts(self.h, Path(self.tmp.name) / "alerts.json",
                             lambda text, png, buttons: self.sent.append((text, png, buttons)),
                             clock=lambda: self.now[0])

    def run_minutes(self, minutes, indoor=lambda m: 22.0, mode="heat", timer=False, step=60, a=None, setpoint=23):
        start = self.now[0]
        for m in range(0, minutes * 60 // step + 1):
            self.now[0] = start + m * step
            self.h.record(True, mode, setpoint, indoor(m * step / 60))   # the server records every poll too
            (a or self.a).check(True, mode, setpoint, indoor(m * step / 60), timer)

    def test_window_open_once_per_session(self):
        self.run_minutes(30, indoor=lambda m: 22.0 if m < 20 else 22.0 - (m - 20) * 0.2)
        [(text, _, buttons)] = self.sent
        self.assertIn("Window open?", text)
        self.assertIn("fell from 22.0", text)
        self.assertEqual(buttons[0], alerts.OFF)
        self.a.check(False, "heat", 23, 19.0, False)            # off and on again: a new session may alert again
        self.run_minutes(30, indoor=lambda m: 22.0 if m < 20 else 22.0 - (m - 20) * 0.2)
        self.assertEqual(len(self.sent), 2)

    def test_slow_change_and_quiet_hours_do_not_alert(self):
        self.run_minutes(60, indoor=lambda m: 22.0 - m * 0.02)   # 1.2 °C per hour: normal
        self.a.check(False, "heat", 23, 20.8, False)
        self.now[0] = local(2026, 12, 8, 23, 30)
        self.run_minutes(30, indoor=lambda m: 22.0 - m * 0.2)    # fast, but at night
        self.assertEqual(self.sent, [])

    def test_no_window_alert_above_the_setpoint(self):
        # Reported case: heating, set 22, room 25.0 -> 23.5 in 10 min: the inverter idles, nothing is wrong.
        self.run_minutes(10, indoor=lambda m: 25.0 - m * 0.15, setpoint=22)
        self.assertEqual(self.sent, [])

    def test_no_long_alert_with_off_timer(self):
        self.run_minutes(250, timer=True)
        self.assertEqual(self.sent, [])

    def test_cooling_rise(self):
        self.run_minutes(10, indoor=lambda m: 24.0 + m * 0.2, mode="cool")
        self.assertIn("rose from 24.0", self.sent[0][0])

    def test_long_session_repeats_and_survives_a_restart(self):
        self.run_minutes(120)
        self.a = self.make()                                       # deploy: new Alerts, start comes from history
        self.run_minutes(65)
        [(text, _, buttons)] = self.sent
        self.assertIn("on for 3 h", text)
        self.assertEqual(buttons, [alerts.OFF, alerts.DOWN, alerts.IGNORE])
        self.a = self.make()                                       # a restart doesn't repeat it early
        self.run_minutes(110)                                      # 4 h 55 min
        self.assertEqual(len(self.sent), 1)
        self.run_minutes(130)                                      # 7 h 5 min: reminders at 5 h and 7 h
        self.assertEqual(len(self.sent), 3)
        self.assertIn("on for 5 h", self.sent[1][0])
        self.assertIn("on for 7 h", self.sent[2][0])

    def test_night_without_timer(self):
        self.now[0] = local(2026, 12, 9, 1, 5)
        self.a.check(True, "heat", 23, 22.0, True)                # has a timer: fine
        self.assertEqual(self.sent, [])
        self.a.check(True, "heat", 23, 22.0, False)
        self.a.check(True, "heat", 23, 22.0, False)
        [(text, _, buttons)] = self.sent
        self.assertIn("still on at 01:05", text)
        self.assertIn(alerts.TIMER, buttons)

    def test_mute(self):
        self.a.mute(24)
        self.run_minutes(30, indoor=lambda m: 22.0 - m * 0.2)
        self.assertEqual(self.sent, [])
        self.assertTrue(self.make().muted)                         # saved in alerts.json
        self.a.mute(0)
        self.assertFalse(self.a.muted)

    def test_weekly_summary(self):
        self.now[0] = local(2026, 12, 2, 10)                       # Wednesday of the previous week
        self.h.record(True, "heat", 22, 20.0)
        for m in range(1, 91):
            self.now[0] += 60
            self.h.record(m < 90, "heat", 22, 20.0 + m / 60)
        self.now[0] = local(2026, 12, 7, 8, 55)                    # Monday, before 09:00
        self.a.check(False, "heat", 22, 20.0, False)
        self.assertEqual(self.sent, [])
        self.now[0] = local(2026, 12, 7, 9, 0)
        self.a.check(False, "heat", 22, 20.0, False)
        self.make().check(False, "heat", 22, 20.0, False)         # after a restart: not again
        [(text, png, buttons)] = self.sent
        self.assertIn("AC on 1 h 30 min in 1 session(s)", text)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIsNone(buttons)

    def test_week_bounds(self):
        self.assertEqual(alerts.week_bounds(local(2026, 12, 9, 12)),
                         (local(2026, 11, 30, 0), local(2026, 12, 7, 0)))


class LocalActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.fake = FakeAc(HEAT21)
        cls.ac = server.Ac("192.168.0.5", d / "state.json", connect=cls.fake.connect,
                           alerts=alerts.Alerts(history.History(d / "h.db"), d / "alerts.json", lambda *a: None))
        cls.ac.refresh()
        cls.key = server.local_key_file(d)
        handler = server.make_handler(cls.ac, server.Auth(server.hash_password("x" * 12, iterations=1000)),
                                      local_key=cls.key)
        handler.log_message = lambda *a: None
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def post(self, action, headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        conn.request("POST", "/local/action", json.dumps({"action": action}),
                     {"Content-Type": "application/json", **headers})
        res = conn.getresponse()
        body = json.loads(res.read())
        conn.close()
        return res.status, body

    def test_key_required_and_tunnel_refused(self):
        self.assertEqual(self.post("off", {})[0], 403)
        self.assertEqual(self.post("off", {"X-Local-Key": "wrong"})[0], 403)
        self.assertEqual(self.post("off", {"X-Local-Key": self.key, "CF-Connecting-IP": "1.2.3.4"})[0], 403)

    def test_actions(self):
        k = {"X-Local-Key": self.key}
        start = self.ac.state.setpoint
        self.assertEqual(self.post("down", k), (200, {"text": f"Set temperature: {start - 1} °C."}))
        self.assertEqual(self.post("bogus", k)[0], 400)
        self.assertIn("muted until", self.post("mute", k)[1]["text"])
        self.assertEqual(self.post("unmute", k)[1]["text"], "Alerts are on again.")
        self.assertEqual(self.post("off", k), (200, {"text": "AC turned off."}))
        self.assertFalse(self.ac.state.power)

    def test_set_state_settimer(self):
        k = {"X-Local-Key": self.key}
        self.assertEqual(self.post("state", k)[1]["host"], "192.168.0.5")
        status, body = self.post_raw({"action": "set", "fields": {"power": True, "mode": "cool", "fan": "3"}}, k)
        self.assertEqual((status, body["state"]["mode"], body["state"]["fan"]), (200, "cool", "3"))
        self.assertEqual(self.post_raw({"action": "set", "fields": {"setpoint": 99}}, k)[0], 400)   # allow-list
        self.assertEqual(self.post_raw({"action": "set", "fields": {"evil": 1}}, k)[0], 400)
        status, body = self.post_raw({"action": "settimer", "minutes": 90}, k)
        self.assertEqual(body["state"]["off_timer"], {"enabled": True, "minutes": 90})

    def test_telegram_panel(self):
        d, port = Path(self.tmp.name), self.httpd.server_address[1]
        p = tgmenu.handle(d, [], port)                                 # typed /ac: new message
        self.assertNotIn("edit", p)
        self.assertIn("Room", p["text"])
        datas = [data for row in p["buttons"] for _, data in row]
        self.assertTrue(all(len(x) <= 64 and len(x.split()[-1]) <= 20 for x in datas), datas)
        self.assertIn("ac m pg-mode", datas)
        p = tgmenu.handle(d, ["m", "pw-1"], port)
        self.assertTrue(p["edit"] and self.ac.state.power)
        p = tgmenu.handle(d, ["m", "mode-heat"], port)
        self.assertEqual(self.ac.state.mode.name, "HEAT")
        sp = self.ac.state.setpoint
        tgmenu.handle(d, ["m", f"t-{sp + 1}"], port)
        self.assertEqual(self.ac.state.setpoint, sp + 1)
        tgmenu.handle(d, ["m", "vs-4"], port)
        self.assertEqual(self.ac.state.vswing, 4)
        tgmenu.handle(d, ["m", "eco-1"], port)
        self.assertTrue(self.ac.state.eco)
        p = tgmenu.handle(d, ["m", "tm-45"], port)
        self.assertIn("Off timer: in 45 min", p["text"])
        for page in ("mode", "fan", "vs", "hs", "timer", "stats"):
            self.assertIn("« Back", str(tgmenu.handle(d, ["m", f"pg-{page}"], port)["buttons"]), page)
        self.assertIn("●", str(tgmenu.handle(d, ["m", "pg-mode"], port)["buttons"]))
        p = tgmenu.handle(d, ["m", "t-99"], port)                     # refused by the server: panel + warning
        self.assertIn("⚠️ setpoint must be 16..30", p["text"])
        self.assertIn("unknown button", tgmenu.handle(d, ["m", "rm-rf"], port))
        self.assertEqual(tgmenu.handle(d, ["unmute"], port), "Alerts are on again.")

    def post_raw(self, payload, headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        conn.request("POST", "/local/action", json.dumps(payload), {"Content-Type": "application/json", **headers})
        res = conn.getresponse()
        body = json.loads(res.read())
        conn.close()
        return res.status, body


if __name__ == "__main__":
    unittest.main()
