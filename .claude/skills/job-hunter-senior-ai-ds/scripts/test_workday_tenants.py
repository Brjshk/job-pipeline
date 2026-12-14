"""2026-12-08: a throttled/forbidden Workday tenant must not pause the other tenants."""
import io, threading, time, unittest, urllib.error
from unittest import mock
import sources


def fake_urlopen(behaviour):
    def _open(req, timeout=20):
        host = req.full_url.split("/")[2]
        code = behaviour.get(host, 200)
        if code != 200:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(b""))
        r = mock.MagicMock()
        r.read.return_value = b'{"ok": true}'
        r.headers = {}
        r.__enter__.return_value = r
        return r
    return _open


class WorkdayTenantIsolation(unittest.TestCase):
    def setUp(self):
        self.http = sources.Http(threading.Event(), spacing={"workday": 0.0}, breaker=2)

    def test_403_tenant_dropped_others_fine(self):
        beh = {"bad.wd1.myworkdayjobs.com": 403}
        with mock.patch("urllib.request.urlopen", fake_urlopen(beh)):
            for _ in range(3):
                self.http.get("https://bad.wd1.myworkdayjobs.com/wday/cxs/bad/x/jobs", tries=1)
            t0 = time.time()
            ok = self.http.json("https://good.wd5.myworkdayjobs.com/wday/cxs/good/x/jobs", tries=1)
        self.assertEqual(ok, {"ok": True})
        self.assertLess(time.time() - t0, 2)
        self.assertIn("bad.wd1.myworkdayjobs.com", self.http.dead)
        self.assertNotIn("good.wd5.myworkdayjobs.com", self.http.dead)
        self.assertIn("http403", self.http.stats["workday:bad"])

    def test_429_bench_is_per_tenant(self):
        beh = {"slow.wd1.myworkdayjobs.com": 429}
        with mock.patch("urllib.request.urlopen", fake_urlopen(beh)), mock.patch.object(self.http.stop, "wait",
                                                                                         return_value=False):
            for _ in range(4):
                self.http.get("https://slow.wd1.myworkdayjobs.com/wday/cxs/slow/x/jobs", tries=1)
            self.assertGreater(self.http.cool.get("slow.wd1.myworkdayjobs.com", 0), time.time())
            self.assertLessEqual(self.http.cool.get("workday", 0), time.time())  # shared slot NOT paused
            self.assertIsNone(self.http.get("https://slow.wd1.myworkdayjobs.com/wday/cxs/slow/x/jobs", tries=1))
            self.assertEqual(self.http.json("https://fast.wd3.myworkdayjobs.com/wday/cxs/fast/x/jobs", tries=1),
                             {"ok": True})
        self.assertGreaterEqual(self.http.stats["workday"]["ok"], 1)


if __name__ == "__main__":
    unittest.main()
