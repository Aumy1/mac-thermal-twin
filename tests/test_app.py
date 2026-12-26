"""REQ-17 to REQ-19: report, comparison and the local web app."""
import http.client
import json
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT)]

from telemetry.app import Session, make_server, report_html
from telemetry.checkup import build_report, compare, throttling, verdict
from telemetry.demo import fill, simulate
from telemetry.control import PROFILES
from telemetry.storage import Store


class Shared(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "t.sqlite"
        cls.store = Store(cls.db)
        fill(cls.store)
        cls.a, cls.b = (build_report(cls.store, i, materials=False) for i in (1, 2))

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        cls.tmp.cleanup()


class Reports(Shared):
    def test_req17_throttling_is_measured(self):
        held = self.a["throttling"]["held"]
        self.assertLess(held, 0.95)
        self.assertGreater(self.a["throttling"]["slowed_after_s"], 10)
        rows = simulate(PROFILES["quick"], limit_c=500)
        self.assertAlmostEqual(throttling(rows, "p_mhz")["held"], 1.0)

    def test_req17_verdicts(self):
        t = {"peak": 1, "end": 1, "held": 1.0, "slowed_after_s": None}
        self.assertEqual(verdict("complete", [], t)["level"], "good")
        self.assertEqual(verdict("complete", ["battery 43 C"], t)["title"], "Safety limit reached")
        self.assertEqual(verdict("aborted", [], t)["title"], "Test stopped early")
        self.assertEqual(verdict("complete", [], None)["title"], "Test too short")

    def test_req17_report_is_valid_json_and_marked_simulated(self):
        json.dumps(self.a, allow_nan=False)
        self.assertTrue(self.a["simulated"])
        self.assertEqual({len(v) for v in self.a["series"].values()}, {len(self.a["series"]["t_s"])})

    def test_req17_label_cannot_break_out_of_the_report(self):
        html = report_html({**self.a, "label": "</script><script>alert(1)</script>"})
        self.assertNotIn("</script><script>alert", html)
        self.assertEqual(html.count("</script>"), 1)

    def test_req18_finds_a_real_improvement(self):
        c = compare(self.a, self.b)
        self.assertEqual(c["verdict"], "Cooling got better")
        self.assertAlmostEqual(c["percent"], 100 * (4.0 - 4.6) / 4.6, delta=2)
        self.assertEqual(compare(self.b, self.a)["verdict"], "Cooling got worse")

    def test_req18_noise_is_not_an_improvement(self):
        self.assertEqual(compare(self.a, self.a)["verdict"], "No clear change in cooling")
        slightly = json.loads(json.dumps(self.a))
        slightly["fit"]["r_total"] *= 0.97
        self.assertEqual(compare(self.a, slightly)["verdict"], "No clear change in cooling")


class Server(Shared):
    def setUp(self):
        self.calls = []

        def recorder(cfg, store, stop, on_sample):
            self.calls.append(cfg)
            on_sample(1, {"t_s": 1.0, "phase": "idle", "die_c": 30.0})
            stop.wait(5)
            return 1
        self.session = Session(self.db, {"model": "x"}, recorder=recorder)
        self.server = make_server(self.session)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.token = re.search(r'"token": "([^"]+)"', self.req("GET", "/")[1]).group(1)

    def tearDown(self):
        self.session.close()
        self.server.shutdown()
        self.server.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
        r = c.getresponse()
        text = r.read().decode()
        c.close()
        return r.status, text

    def api(self, method, path, body=None):
        s, t = self.req(method, "/api/" + path, body, {"X-Token": self.token})
        return s, json.loads(t)

    def test_req19_other_sites_are_refused(self):
        self.assertEqual(self.req("POST", "/api/start", {"profile": "quick"})[0], 403)
        self.assertEqual(self.req("GET", "/api/runs", headers={"X-Token": "wrong"})[0], 403)
        self.assertEqual(self.req("GET", "/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_req19_one_test_at_a_time_and_stop(self):
        self.assertEqual(self.api("POST", "start", {"profile": "quick", "load": "cpu"})[0], 200)
        status, err = self.api("POST", "start", {"profile": "quick"})
        self.assertEqual((status, err["error"]), (400, "a test is already running"))
        time.sleep(0.2)
        self.assertEqual(self.api("GET", "status/0")[1]["state"], "running")
        self.api("POST", "stop", {})
        for _ in range(50):
            if self.api("GET", "status/0")[1]["state"] == "done":
                return
            time.sleep(0.1)
        self.fail("the test did not stop")

    def test_req19_bad_requests(self):
        for body in ({"profile": "nope"}, {"load": "x"}, {"profile": []}, [1]):
            self.assertEqual(self.api("POST", "start", body)[0], 400)
        self.assertEqual(self.api("GET", "run/999")[0], 400)
        self.assertEqual(self.api("GET", "run/abc")[0], 400)
        self.assertEqual(self.api("GET", "nothing")[0], 404)

    def test_req26_solved_models_are_kept(self):
        first = self.session.twin(0)
        t = time.monotonic()
        again = Session(self.db, {}).twin(0)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual(json.dumps(first), json.dumps(again))

    def test_req26_3d_view_is_served_and_exported(self):
        from telemetry.app import twin_html
        self.assertEqual(self.req("GET", "/api/twin/0")[0], 403)
        status, page = self.req("GET", "/twin")
        self.assertEqual(status, 200)
        self.assertNotIn("/*THREE*/", page)
        status, d = self.api("GET", "twin/1")
        self.assertEqual(status, 200)
        self.assertIsNotNone(d["fitted"])
        n = {len(v) for k, v in d["run"].items() if isinstance(v, list)}
        self.assertEqual(n, {len(d["run"]["t"])})
        self.assertAlmostEqual(d["run"]["room"], 21, delta=1)
        html = twin_html(self.session, 1)
        self.assertIsNone(re.search(r"<(script|link|img)[^>]+(src|href)=", html))  # nothing loaded from outside
        self.assertEqual(html.count("</script>"), 2)

    def test_req32_other_airs_can_be_viewed(self):
        page = self.req("GET", "/twin?mac=MacBookAir10,1")[1]
        self.assertIn('"layout": "m1"', page)
        self.assertIn('"now": false', page)                    # no live numbers from this Mac on another one
        self.assertIn('"runs": []', page)
        self.assertIn('"layout": "15"', self.req("GET", "/twin?mac=<script>")[1])
        self.assertEqual(self.api("GET", "air/Mac99,1")[0], 400)
        status, d = self.api("GET", "air/MacBookAir10%2C1")
        self.assertEqual(status, 200)
        self.assertEqual(d["assumed"]["layers"][1]["name"], "Aluminium plate")
        self.assertEqual(self.api("GET", "air/Mac17,4")[1], self.session.twin(0))
        self.session.running = lambda: True                    # solving would heat the chip being tested
        self.assertEqual(self.api("GET", "air/Mac14,2")[0], 400)

    def test_req30_live_view_uses_the_newest_long_test_of_this_mac(self):
        self.assertIn('"now": true', self.req("GET", "/twin")[1])
        self.assertEqual(self.req("GET", "/api/live_model")[0], 403)
        self.assertEqual(self.api("GET", "live_model")[1], {"fitted": None})  # simulated runs do not count
        real = [{**r, "simulated": False} for r in self.session.runs()]
        self.session.runs = lambda: real
        m = self.api("GET", "live_model")[1]
        self.assertEqual(m["id"], max(r["id"] for r in real))
        self.assertAlmostEqual(m["room"], 21, delta=1)
        t = time.monotonic()
        self.assertEqual(self.session.live_model(), m)
        self.assertLess(time.monotonic() - t, 1.0)             # kept, because solving would heat the chip

    def test_req19_layout_notes_reach_the_log(self):
        with self.assertLogs("thermal", "INFO") as seen:
            self.assertEqual(self.api("POST", "note", {"text": "layout: ok"})[0], 200)
        self.assertIn("layout: ok", seen.output[0])
        self.assertEqual(self.api("POST", "note", [1])[0], 400)

    def test_req19_runs_and_compare(self):
        self.assertEqual(len(self.api("GET", "runs")[1]), 2)
        self.assertEqual(self.api("GET", "compare/1/2")[1]["verdict"], "Cooling got better")


if __name__ == "__main__":
    unittest.main()
