"""Offline tests for rate-limit handling, the posting cache and LinkedIn retries. Run: python scripts/test_sources.py"""
import email.message
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from collections import Counter
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources  # noqa: E402

URL = "https://limited.example/x"


def refuse(code=429, retry=None):
    h = email.message.Message()
    if retry is not None:
        h["Retry-After"] = str(retry)
    return urllib.error.HTTPError(URL, code, "no", h, None)


class Reply(io.BytesIO):
    headers = {}


def answers(*items):
    queue = list(items)

    def urlopen(req, timeout=0):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return Reply(item.encode())
    return mock.patch("urllib.request.urlopen", urlopen)


class RateLimit(unittest.TestCase):
    def test_429_waits_as_long_as_asked(self):
        http = sources.Http(threading.Event(), spacing={"limited.example": 0.1})
        started = time.time()
        with answers(refuse(retry=4), "fine"):
            self.assertEqual(http.get(URL), "fine")
        self.assertGreaterEqual(time.time() - started, 3.9)
        self.assertEqual(http.spacing["limited.example"], 0.1)

    def test_pause_applies_to_other_requests_for_the_host(self):
        http = sources.Http(threading.Event(), spacing={})
        http._pause("limited.example", 1.0)
        started = time.time()
        with answers("fine"):
            http.get(URL)
        self.assertGreaterEqual(time.time() - started, 0.9)

    @mock.patch.object(sources, "MAX_BENCHES", 0)  # abandon at the first throttle instead of pausing for minutes
    def test_long_retry_after_leaves_the_host_alone(self):
        http = sources.Http(threading.Event(), spacing={})
        with answers(refuse(retry=3600)):
            self.assertIsNone(http.get(URL))
        self.assertIn("limited.example", http.dead)

    @mock.patch.object(sources, "MAX_BENCHES", 0)  # abandon at the first throttle instead of pausing for minutes
    def test_repeated_refusals_still_abandon_the_host(self):
        http = sources.Http(threading.Event(), spacing={}, breaker=1)
        with answers(refuse(403)):
            self.assertIsNone(http.get(URL, tries=3))
        self.assertIn("limited.example", http.dead)

    def test_network_errors_are_named(self):
        http = sources.Http(threading.Event(), spacing={})
        with answers(TimeoutError(), "fine"):
            http.get(URL)
        self.assertEqual(http.stats["limited.example"]["neterr_TimeoutError"], 1)

    @mock.patch.object(sources, "MAX_BENCHES", 0)  # abandon at the first throttle instead of pausing for minutes
    def test_mixed_successes_cannot_hide_a_throttling_host(self):
        http = sources.Http(threading.Event(), spacing={}, breaker=6)
        for _ in range(8):  # alternating OK / 429 never gives 6 strikes in a row
            with answers("fine"):
                http.get(URL)
            with answers(refuse(429)):
                http.get(URL, tries=1)
        self.assertIn("limited.example", http.dead)

    def test_429_without_retry_after_slows_the_pace(self):
        http = sources.Http(threading.Event(), spacing={"limited.example": 0.1}, breaker=99)
        with answers(refuse(429), "fine"):
            http.get(URL, tries=2)
        self.assertAlmostEqual(http.spacing["limited.example"], 0.15)


class Cache(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "cache.json")

    def test_saved_entries_come_back_and_merge(self):
        a, b = sources.PostingCache(self.path, 2), sources.PostingCache(self.path, 2)
        a.put("li:1", {"jd": "one"})
        b.put("li:2", {"jd": "two"})
        a.save()
        b.save()
        c = sources.PostingCache(self.path, 2)
        self.assertEqual((c.get("li:1"), c.get("li:2"), c.hits), ({"jd": "one"}, {"jd": "two"}, 2))

    def test_old_entries_expire(self):
        with open(self.path, "w") as f:
            json.dump({"li:1": [time.time() - 3 * 86400, {"jd": "old"}]}, f)
        self.assertIsNone(sources.PostingCache(self.path, 2).get("li:1"))

    def test_zero_days_disables_and_damage_is_ignored(self):
        with open(self.path, "w") as f:
            f.write("{broken")
        self.assertIsNone(sources.PostingCache(self.path, 2).get("li:1"))
        off = sources.PostingCache(self.path, 0)
        off.put("li:1", {})
        off.save()
        with open(self.path) as f:
            self.assertEqual(f.read(), "{broken")


class FakeHttp:
    def __init__(self, posting_failures):
        self.failures, self.posting_calls = posting_failures, 0

    def get(self, url, **kw):
        if "seeMore" in url:
            return ('<li data-entity-urn="urn:li:jobPosting:42">'
                    '<h3 class="base-search-card__title">Staff Data Scientist</h3></li>') \
                if "start=0" in url and "f_WT=2" in url else ""
        self.posting_calls += 1
        if self.failures:
            self.failures -= 1
            return None
        return '<div class="show-more-less-html__markup">Build models.</div>'


class FakeCtx:
    def __init__(self, http, cache):
        self.http, self.cache, self.days = http, cache, 7
        self.stop, self.lock, self.drops, self.got = threading.Event(), threading.Lock(), Counter(), []

    def wants(self, card, location_known=True):
        return True

    def submit(self, card):
        self.got.append(card)

    def error(self, msg):
        raise AssertionError(msg)


class LinkedIn(unittest.TestCase):
    def test_failed_posting_is_retried_then_reused(self):
        cache = sources.PostingCache()
        first = FakeCtx(FakeHttp(posting_failures=1), cache)
        sources.linkedin(first, queries=["staff data scientist"])
        self.assertEqual([c["jd"] for c in first.got], ["Build models."])
        self.assertEqual(first.http.posting_calls, 2)
        second = FakeCtx(FakeHttp(posting_failures=0), cache)
        sources.linkedin(second, queries=["staff data scientist"])
        self.assertEqual((len(second.got), second.http.posting_calls), (1, 0))

    def test_unread_postings_are_counted(self):
        ctx = FakeCtx(FakeHttp(posting_failures=9), sources.PostingCache())
        sources.linkedin(ctx, queries=["staff data scientist"])
        self.assertEqual((ctx.got, ctx.drops["linkedin_postings_unread"]), ([], 1))


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


class PageHttp:
    """Answers each URL with the first fixture whose marker it contains; '' (no more results) otherwise."""

    def __init__(self, pages):
        self.pages, self.calls, self.spacing = pages, [], {}

    def get(self, url, **kw):
        self.calls.append(url)
        return next((body for marker, body in self.pages if marker in url), "")

    def json(self, url, **kw):
        t = self.get(url)
        return json.loads(t) if t else None


class BigCoCtx(FakeCtx):
    def __init__(self, http):
        super().__init__(http, sources.PostingCache())
        self.days, self.urls = 10_000, set()

    def first_time(self, url):
        if url in self.urls:
            return False
        self.urls.add(url)
        return True

    def is_fresh(self, posted):
        return True


class BigCoCareerSites(unittest.TestCase):
    """2026-12-04 sources, parsed from trimmed real payloads saved in scripts/fixtures/."""

    def test_amazon_rows_become_full_cards(self):
        ctx = BigCoCtx(PageHttp([("offset=0", fixture("amazon_search.json"))]))
        sources.amazon(ctx)
        by_id = {c["job_id"]: c for c in ctx.got}
        self.assertTrue(by_id)
        c = next(c for c in ctx.got if "Sunnyvale" in c["location"])
        self.assertEqual((c["company"], c["ats"]), ("Amazon", "Amazon Jobs"))
        self.assertEqual(c["url"], f"https://www.amazon.jobs/en/jobs/{c['job_id']}")
        self.assertRegex(c["posted"], r"^\d{4}-\d\d-\d\d$")
        self.assertIn("Preferred Qualifications", c["jd"])
        self.assertIn("Basic Qualifications", c["jd"])
        self.assertIsNotNone(sources.salary(c["pay_text"])[1])
        self.assertEqual(len(ctx.got), len(by_id))  # same posting from two searches is submitted once

    def test_apple_merges_location_rows_and_reads_details(self):
        ctx = BigCoCtx(PageHttp([("/details/200697510/", fixture("apple_detail.html")),
                                 ("page=1", fixture("apple_search.html"))]))
        sources.apple(ctx)
        c = next(c for c in ctx.got if c["job_id"] == "200697510")
        self.assertEqual((c["company"], c["ats"], c["posted"]), ("Apple", "Apple Jobs", "2026-12-03"))
        self.assertIn("Cupertino", c["location"])
        self.assertIn("Minimum Qualifications", c["jd"])
        self.assertTrue(c["url"].startswith("https://jobs.apple.com/en-us/details/200697510/"))
        # 200697359 is listed once per city (San Diego + Sunnyvale): one card, both cities
        searched = [u for u in ctx.http.calls if "/details/200697359/" in u]
        self.assertEqual(len(searched), 1)

    def test_google_results_page_parses_without_paging(self):
        ctx = BigCoCtx(PageHttp([("/jobs/results?", fixture("google_results.html"))]))
        sources.google(ctx)
        self.assertFalse(any("page=" in u for u in ctx.http.calls))  # robots.txt: result pages past 1 are off limits
        c = next(c for c in ctx.got if c["job_id"] == "111403464415683270")
        self.assertEqual((c["title"], c["ats"]), ("Staff Software Engineer, Gemini", "Google Careers"))
        self.assertIn("Mountain View", c["location"])
        self.assertEqual(sources.salary(c["pay_text"])[:2], (207000.0, 300000.0))
        self.assertIn("Qualifications", c["jd"])
        self.assertEqual(len(ctx.got), 2)


if __name__ == "__main__":
    unittest.main()
