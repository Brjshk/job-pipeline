"""Tests for the Job Researcher additions to search.py (2026-12-07): Market Intel tiers, hot-first order,
priority, --skip-avoid and the jobs.json handoff.  python test_researcher.py"""
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import search  # noqa: E402

FAKE_TIERS = {"databricks": "hot", "microsoft": "warm", "intuit": "avoid", "tinyco": "cold"}


class Base(unittest.TestCase):
    def setUp(self):
        self._old = search._TIERS
        search._TIERS = dict(FAKE_TIERS)

    def tearDown(self):
        search._TIERS = self._old


class Tiers(Base):
    def test_lookup_and_suffixes(self):
        self.assertEqual(search.market_tier("Databricks, Inc."), "hot")
        self.assertEqual(search.market_tier("databricksai"), "hot")  # board slug variant
        self.assertEqual(search.market_tier("Nobody"), "unknown")

    def test_rank(self):
        ranks = [search.tier_rank(n) for n in ("Databricks", "Microsoft", "Nobody", "TinyCo", "Intuit")]
        self.assertEqual(ranks, [0, 1, 2, 2, 3])

    def test_job_order_tier_before_ats_ease(self):
        def job(tier, ats):
            return {"company_tier": tier, "detected_ats": ats, "job_age_days": 1, "fit": 70}
        jobs = [job("avoid", "Greenhouse"), job("unknown", "Greenhouse"), job("hot", "Workday"), job("warm", "Ashby")]
        self.assertEqual([j["company_tier"] for j in sorted(jobs, key=search.order)],
                         ["hot", "warm", "unknown", "avoid"])


class Priority(Base):
    def _job(self, tier):
        j = {"salary_max": 250000, "hourly_rate": None, "job_age_days": 1, "fit": 80, "location_class": "remote",
             "experience_required": "8+ years", "job_title": "Staff Data Scientist", "matched": ["python"] * 5,
             "missing": [], "bucket": "qualified", "salary_unknown": False, "salary_min": 200000,
             "work_mode": "Remote", "location": "Remote US", "failed_filter": "", "weak_reasons": [],
             "company_tier": tier}
        search.score_job(j)
        return j

    def test_bonus_does_not_change_match_score(self):
        hot, avoid, plain = self._job("hot"), self._job("avoid"), self._job("unknown")
        self.assertEqual(hot["match_score"], plain["match_score"])
        self.assertEqual(hot["priority"], plain["match_score"] + 10)
        self.assertEqual(avoid["priority"], plain["match_score"] - 15)
        self.assertEqual(plain["priority"], plain["match_score"])


class SkipAvoid(Base):
    def _ctx(self, skip):
        a = SimpleNamespace(skip_avoid=skip, remote_only=False, min_salary=180000, min_hourly=100, days=7)
        ctx = search.Context.__new__(search.Context)
        ctx.a, ctx.excluded_companies, ctx.found = a, set(), {}
        ctx.seen = SimpleNamespace(check=lambda *x: None)
        ctx.is_fresh = lambda posted: True
        import threading
        from collections import Counter
        ctx.lock, ctx.drops = threading.Lock(), Counter()
        return ctx

    def test_flag_only_by_default(self):
        ctx = self._ctx(False)
        self.assertTrue(ctx.wants({"company": "Intuit", "title": "Staff Data Scientist"}))

    def test_skip_when_asked(self):
        ctx = self._ctx(True)
        self.assertFalse(ctx.wants({"company": "Intuit", "title": "Staff Data Scientist"}))
        self.assertEqual(ctx.drops["market_avoid"], 1)
        self.assertTrue(ctx.wants({"company": "Databricks", "title": "Staff Data Scientist"}))


class JobsJson(Base):
    def test_handoff_shape_and_order(self):
        jobs = [{"ref": "Q1", "company": "Intuit", "job_title": "Staff DS", "direct_apply_url": "https://a/1",
                 "jd": "text a", "match_score": 80},  # old run: no tier/priority yet -> filled at finalize
                {"ref": "Q2", "company": "Databricks", "job_title": "Senior MLE", "direct_apply_url": "https://b/2",
                 "jd": "text b", "match_score": 78, "priority": 1, "company_tier": "cold"}]  # stale tag -> re-tagged
        with tempfile.TemporaryDirectory() as d:
            path = search.write_jobs_json(d, jobs)
            with open(path, encoding="utf-8") as f:
                rows = json.load(f)
        self.assertEqual([r["company"] for r in rows], ["Databricks", "Intuit"])
        self.assertEqual([r["priority"] for r in rows], [88, 65])
        for r in rows:  # generate_resumes.py reads these four keys
            for k in ("company", "title", "jd", "url"):
                self.assertTrue(r[k], k)
            self.assertNotIn("job_title", r)
        self.assertEqual(rows[0]["company_tier"], "hot")


if __name__ == "__main__":
    unittest.main(verbosity=1)
