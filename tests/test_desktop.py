"""REQ-28 and REQ-29: the Mac app's backend, driven the way the app drives it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from telemetry import desktop
from telemetry.app import Monitor, Session
from telemetry.control import PROFILES, Profile
from telemetry.storage import Store

FAKES = str(ROOT / "tests" / "fakes.py")
# Reads the AppleScript on stdin and does what macOS would, without the password dialog.
FAKE_OSASCRIPT = r'''
import re, subprocess, sys
text = sys.stdin.read()
assert "with administrator privileges" in text
shell = re.search(r'do shell script "((?:[^"\\]|\\.)*)"', text).group(1).replace('\\"', '"').replace("\\\\", "\\")
subprocess.run(["/bin/sh", "-c", re.sub(r"exec .*? > ", "exec " + sys.argv[1] + " > ", shell, count=1)])
'''


class Desktop(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "osa.py").write_text(FAKE_OSASCRIPT)
        self.flag = self.dir / "flag"
        self.old = desktop.OSASCRIPT, PROFILES["quick"]
        PROFILES["quick"] = Profile(0.5, 1, 1)

    def tearDown(self):
        desktop.OSASCRIPT, PROFILES["quick"] = self.old
        shutil.rmtree(self.dir)

    def session(self, power):
        desktop.OSASCRIPT = [sys.executable, str(self.dir / "osa.py"), power]
        flag = str(self.flag)

        class Cfg(desktop.DesktopConfig):
            def __init__(self, **k):
                super().__init__(**{**k, "interval_s": 0.05})
                self.load.commands = lambda s: [[sys.executable, FAKES, "stress", flag, "60"]]

            def sensor_cmd(self):
                return [sys.executable, FAKES, "sensors", flag, "0.05"]
        return Session(self.dir / "t.sqlite", {}, config=Cfg)

    def finish(self, s):
        s.start({"profile": "quick"})
        s.thread.join(timeout=40)
        self.assertFalse(s.running())
        return s.status(0)

    def test_req28_records_through_the_admin_pipe(self):
        st = self.finish(self.session(f"{sys.executable} {FAKES} power {self.flag} 0.05"))
        self.assertEqual(st["state"], "done", st)
        store = Store(self.dir / "t.sqlite")
        self.assertEqual({r["phase"] for r in store.samples(1)}, {"idle", "heat", "cool"})
        store.close()
        self.assertFalse(self.flag.exists())

    def test_req28_reader_gone_means_powermetrics_ends(self):
        self.finish(self.session(f"{sys.executable} {FAKES} power {self.flag} 0.05"))
        time.sleep(0.6)
        ps = subprocess.run(["ps", "-Ao", "args"], capture_output=True, text=True).stdout
        self.assertNotIn(f"power {self.flag}", ps)

    def test_req28_failure_shows_the_real_reason(self):
        with self.assertLogs("thermal", "ERROR"):
            st = self.finish(self.session("sh -c 'echo unrecognized sampler >&2; exit 1'"))
        self.assertEqual(st["state"], "error")
        self.assertIn("unrecognized sampler", st["error"])
        self.assertFalse(st["cancelled"])

    def test_req28_cancelled_password_is_not_an_error(self):
        s = self.session("true")
        desktop.OSASCRIPT = ["/bin/sh", "-c", "echo 'execution error: User canceled. (-128)' >&2; exit 1"]
        with self.assertLogs("thermal"):
            st = self.finish(s)
        self.assertTrue(st["cancelled"])

    def test_req29_monitor_reads_and_then_rests(self):
        m = Monitor(idle_s=0.5)
        m.command = lambda: [sys.executable, FAKES, "sensors", str(self.flag), "0.05"]
        now = m.read()
        self.assertAlmostEqual(now["die_c"], 22.5, delta=1)
        proc = m.source.proc
        time.sleep(1.6)
        self.assertIsNotNone(proc.poll())        # nobody is looking, so it stopped
        self.assertIsNotNone(m.read()["die_c"])  # and it starts again on demand
        m.close()

    def test_req29_backend_starts_answers_and_stops_with_the_app(self):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.Popen([sys.executable, "-m", "telemetry", "--db", str(self.dir / "d" / "t.sqlite"), "desktop"],
                             cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        hello = json.loads(p.stdout.readline())
        url = f"http://127.0.0.1:{hello['port']}/"
        req = urllib.request.Request(url + "api/runs", headers={"X-Token": hello["token"]})
        self.assertEqual(json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req)), [])
        page = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url + "?embedded").read().decode()
        self.assertIn('"embedded": true', page)
        p.stdin.close()
        self.assertEqual(p.wait(timeout=10), 0)
        p.stdout.close()
        self.assertTrue((self.dir / "d" / "app.log").exists())


if __name__ == "__main__":
    unittest.main()
