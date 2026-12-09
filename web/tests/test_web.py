import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tools"))
import heproto as hp  # noqa: E402
import server  # noqa: E402

# Real frames captured from the AC (same as src/HomeEasy.Protocol.Tests/AcStateTests.cs).
HEAT21 = "AAAA12000A0A000C0500D40000000019050000007D"
WITH_TIMER = "AAAA12010A0A000C0501F48000023C19050000005D"  # on, heat, 2-minute off timer running
FIRED = "AAAA12000A0A00040501F48000003C150000000049"       # off timer fired: off, enabled, 0 min
FLAG_ONLY = "AAAA12000A0A000C0501F40000003C1500000000D1"   # on, only the read-only timer flag set


def frame(hexstr: str) -> hp.State:
    return hp.State.parse(bytes.fromhex(hexstr))


class ProtocolTimerRule(unittest.TestCase):
    def test_should_clear_timer_matches_csharp(self):
        with_timer = frame(WITH_TIMER)
        off = hp.State.parse(with_timer.command())
        off.power = False
        no_timer = frame(HEAT21)
        self.assertTrue(hp.should_clear_timer(None, with_timer, False))       # app start
        self.assertFalse(hp.should_clear_timer(None, with_timer, True))       # set by this app
        self.assertFalse(hp.should_clear_timer(no_timer, with_timer, False))  # set while running
        self.assertTrue(hp.should_clear_timer(off, with_timer, False))        # just powered on
        self.assertTrue(hp.should_clear_timer(with_timer, off, True))         # AC is off
        self.assertFalse(hp.should_clear_timer(None, no_timer, False))
        self.assertTrue(hp.should_clear_timer(None, frame(FIRED), False))
        self.assertFalse(hp.should_clear_timer(None, frame(FLAG_ONLY), False))

    def test_clear_timers_command_matches_csharp(self):
        fired = frame(FIRED)
        fired.clear_timers()
        self.assertEqual(fired.command().hex().upper(), "AAAA12010A0A00040501D40000003C1500000000AA")
        self.assertFalse(fired.has_timer)

    def test_set_off_timer(self):
        s = frame(HEAT21)
        s.set_off_timer(90)
        self.assertTrue(s.off_timer and s.timer)
        self.assertEqual(s.off_minutes, 90)
        with self.assertRaises(ValueError):
            s.set_off_timer(1441)


class FakeClient:
    """Acts like the AC: answers status with its frame, applies commands."""

    def __init__(self, ac: "FakeAc"):
        self.ac = ac

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def status(self) -> hp.State:
        if self.ac.down:
            raise OSError("timed out")
        return hp.State.parse(bytes(self.ac.state.raw))

    def send(self, s: hp.State) -> hp.State:
        self.ac.sent.append(s.command().hex().upper())
        self.ac.state = hp.State.parse(s.command())
        return self.status()


class FakeAc:
    def __init__(self, hexstr: str = HEAT21):
        self.state, self.sent, self.down = frame(hexstr), [], False

    def connect(self, host):
        return FakeClient(self)


class AuthTests(unittest.TestCase):
    def test_hash_roundtrip(self):
        h = server.hash_password("correct horse battery", iterations=1000)
        self.assertTrue(server.verify_password("correct horse battery", h))
        self.assertFalse(server.verify_password("wrong", h))
        self.assertFalse(server.verify_password("x", "garbage"))

    def test_lockout_and_expiry(self):
        now = [1000.0]
        auth = server.Auth(server.hash_password("pw", iterations=1000), clock=lambda: now[0])
        for _ in range(server.MAX_FAILURES):
            self.assertIsNone(auth.login("bad"))
        self.assertIs(auth.login("pw"), False)  # locked even with the right password
        now[0] += server.LOCKOUT_SECONDS + 1
        token = auth.login("pw")
        self.assertTrue(auth.valid(token))
        self.assertFalse(auth.valid("other"))
        now[0] += server.SESSION_SECONDS + 1
        self.assertFalse(auth.valid(token))
        token = auth.login("pw")
        auth.logout(token)
        self.assertFalse(auth.valid(token))


class AcTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / "state.json"
        self.now = [10_000.0]

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, fake):
        return server.Ac("192.168.0.5", self.file, connect=fake.connect, clock=lambda: self.now[0])

    def test_leftover_timer_cleared_on_start(self):
        fake = FakeAc(FIRED)
        ac = self.make(fake)
        ac.refresh()
        self.assertEqual(fake.sent, ["AAAA12010A0A00040501D40000003C1500000000AA"])
        self.assertIn("Cleared", ac.snapshot()["note"])

    def test_app_timer_kept_across_restart(self):
        fake = FakeAc(HEAT21)
        ac = self.make(fake)
        ac.refresh()
        ac.set_timer(90)
        self.assertEqual(fake.state.off_minutes, 90)
        restarted = self.make(fake)  # state.json remembers the timer was ours
        restarted.refresh()
        self.assertEqual(len(fake.sent), 1)
        self.assertTrue(restarted.snapshot()["state"]["off_timer"]["enabled"])

    def test_power_on_clears_timer(self):
        fake = FakeAc(FIRED)
        ac = self.make(fake)
        ac.change({"power": True})
        self.assertTrue(fake.state.power)
        self.assertFalse(fake.state.has_timer)

    def test_light_follows_power(self):
        fake = FakeAc(HEAT21)
        ac = self.make(fake)
        ac.change({"power": False})
        self.assertEqual((fake.state.power, fake.state.display), (False, False))
        ac.change({"power": True})
        self.assertEqual((fake.state.power, fake.state.display), (True, True))
        ac.change({"power": False, "display": True})   # explicit light wins
        self.assertEqual((fake.state.power, fake.state.display), (False, True))

    def test_change_fields(self):
        fake = FakeAc()
        ac = self.make(fake)
        ac.change({"setpoint": 22})
        self.assertEqual(fake.sent[-1], "AAAA12010A0A000C0600D40000000019050000007F")  # real command
        ac.change({"mode": "cool", "fan": "turbo", "vswing": 1, "hswing": 13, "eco": True, "display": False})
        s = ac.snapshot()["state"]
        self.assertEqual((s["mode"], s["fan"], s["vswing"], s["hswing"], s["eco"], s["display"]),
                         ("cool", "turbo", 1, 13, True, False))
        ac.change({"fan": "3"})
        self.assertEqual(ac.snapshot()["state"]["fan"], "3")

    def test_invalid_input_never_reaches_ac(self):
        fake = FakeAc()
        ac = self.make(fake)
        for bad in ({}, {"setpoint": 31}, {"setpoint": True}, {"setpoint": "22"}, {"mode": "boost"},
                    {"fan": 7}, {"vswing": 9}, {"hswing": True}, {"power": "yes"}, {"raw": "AAAA"}):
            with self.assertRaises(ValueError, msg=bad):
                ac.change(bad)
        for bad in (0, 1441, "90", True, 1.5):
            with self.assertRaises(ValueError, msg=bad):
                ac.set_timer(bad)
        for bad in ("8.8.8.8", "127.0.0.1", "example.com", None):
            with self.assertRaises(ValueError, msg=bad):
                ac.set_host(bad)
        self.assertEqual(fake.sent, [])

    def test_unreachable_ac_reports_error(self):
        fake = FakeAc()
        fake.down = True
        ac = self.make(fake)
        ac.refresh()
        snap = ac.snapshot()
        self.assertFalse(snap["connected"])
        self.assertIn("Cannot reach AC", snap["error"])


class HttpTests(unittest.TestCase):
    """The real HTTP server on a random port, against the fake AC."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = FakeAc()
        cls.ac = server.Ac("192.168.0.5", Path(cls.tmp.name) / "state.json", connect=cls.fake.connect)
        cls.ac.refresh()
        cls.auth = server.Auth(server.hash_password("secret pw", iterations=1000))
        handler = server.make_handler(cls.ac, cls.auth, discover=lambda t: [{"ip": "192.168.0.5", "mac": "08bc"}])
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        handler.log_message = lambda *a: None
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def request(self, method, path, body=None, cookie=None, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        headers = {"Content-Type": ctype} if body is not None else {}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, json.dumps(body) if isinstance(body, dict) else body, headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res, data

    def login(self):
        res, _ = self.request("POST", "/login", {"password": "secret pw"})
        self.assertEqual(res.status, 200)
        set_cookie = res.getheader("Set-Cookie")
        for attr in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(attr, set_cookie)
        return set_cookie.split(";")[0]

    def test_static_and_health_are_public_api_is_not(self):
        res, body = self.request("GET", "/")
        self.assertEqual(res.status, 200)
        self.assertIn(b"AC Control", body)
        self.assertIn("default-src 'self'", res.getheader("Content-Security-Policy"))
        self.assertEqual(self.request("GET", "/healthz")[0].status, 200)
        self.assertEqual(self.request("GET", "/api/state")[0].status, 401)
        self.assertEqual(self.request("GET", "/api/state", cookie="acweb=forged")[0].status, 401)
        self.assertEqual(self.request("POST", "/api/set", {"power": True})[0].status, 401)
        self.assertEqual(self.request("GET", "/../server.py")[0].status, 404)

    def test_wrong_password(self):
        res, _ = self.request("POST", "/login", {"password": "nope"})
        self.assertEqual(res.status, 401)
        self.auth._failures.clear()

    def test_form_posts_are_rejected(self):
        cookie = self.login()
        res, _ = self.request("POST", "/api/set", "power=true", cookie=cookie,
                              ctype="application/x-www-form-urlencoded")
        self.assertEqual(res.status, 415)

    def test_control_flow(self):
        cookie = self.login()
        res, body = self.request("GET", "/api/state", cookie=cookie)
        self.assertEqual(res.status, 200)
        self.assertTrue(json.loads(body)["connected"])
        res, body = self.request("POST", "/api/set", {"setpoint": 24}, cookie=cookie)
        self.assertEqual(json.loads(body)["state"]["setpoint"], 24)
        res, body = self.request("POST", "/api/set", {"setpoint": 99}, cookie=cookie)
        self.assertEqual(res.status, 400)
        res, body = self.request("POST", "/api/timer", {"minutes": 30}, cookie=cookie)
        self.assertEqual(json.loads(body)["state"]["off_timer"], {"enabled": True, "minutes": 30})
        res, body = self.request("POST", "/api/discover", {}, cookie=cookie)
        self.assertEqual(json.loads(body), [{"ip": "192.168.0.5", "mac": "08bc"}])
        self.assertEqual(self.request("POST", "/logout", {}, cookie=cookie)[0].status, 200)
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[0].status, 401)


if __name__ == "__main__":
    unittest.main()
