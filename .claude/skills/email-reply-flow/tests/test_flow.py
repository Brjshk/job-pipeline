"""Unit tests for the email reply flow. Run:  python -m unittest discover -s tests -v
Memory is redirected to a temp dir so real contacts are never touched."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import categorize  # noqa: E402
import judge as J  # noqa: E402
import memory_store as M  # noqa: E402
from tone_guard import check  # noqa: E402

SAMPLES = {
    "recruiter": {"from": "Priya Shah <priya.shah@acmecorp.com>", "subject": "Senior ML Engineer opportunity at Acme",
                  "body": "Hi Alex, I'm a recruiter at Acme. Your profile looks like a strong fit for our Senior ML Engineer role. Would you be open to a quick chat?"},
    "interview": {"from": "Tom Lee <tom.lee@bigco.com>", "subject": "Interview scheduling - Staff Data Scientist",
                  "body": "Please share your availability next week for a 45 minute technical interview with the panel."},
    "friend": {"from": "Rahul <rahul.k88@gmail.com>", "subject": "yo", "body": "hey dude, wanna catch up this weekend? haha been ages"},
    "family": {"from": "Mom <sunita.s@gmail.com>", "subject": "call", "body": "Beta, call me tonight. Love you. Dad is asking about the family trip."},
    "ats": {"from": "Acme Careers <no-reply@greenhouse.io>", "subject": "Thank you for applying to Acme",
            "body": "We have received your application for Senior Data Scientist. This is an automated message."},
    "scam": {"from": "HR Team <hr.dept.jobs@gmail.com>", "subject": "Job offer - remote data entry",
             "body": "You are hired! Please send your SSN and bank details, then move to Telegram for onboarding."},
    "newsletter": {"from": "The Batch <hello@deeplearning-news.com>", "subject": "This week in AI",
                   "body": "Top stories this week... Unsubscribe | Manage preferences"},
}

PRO_DRAFT = "Hi Priya,\n\nThanks for reaching out. I'd be glad to talk about the Senior ML Engineer role. I'm free Tuesday or Wednesday afternoon PT.\n\nBest regards,\nAlex"
FRIEND_DRAFT = "Hey Rahul! haha yes, been way too long. Saturday evening works, wanna grab dinner? Talk soon"
GOOD_REVIEW = {"answers_question": True, "facts_grounded": True, "clear": True, "issues": []}


class TempMemory(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._saved = (M.MEM_DIR, M.CONTACTS_DIR, M.LEGACY, M.INDEX)
        M.MEM_DIR, M.CONTACTS_DIR = self.tmp, self.tmp / "contacts"
        M.LEGACY, M.INDEX = self.tmp / "contacts.md", self.tmp / "contacts" / "INDEX.md"

    def tearDown(self):
        M.MEM_DIR, M.CONTACTS_DIR, M.LEGACY, M.INDEX = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestCategorize(TempMemory):
    def cat(self, key):
        return categorize.classify_one(dict(SAMPLES[key]))

    def test_samples(self):
        expect = {"recruiter": ("HR/Recruiter", "PROFESSIONAL"), "interview": ("Interview", "PROFESSIONAL"),
                  "friend": ("Friend", "PERSONAL"), "family": ("Family", "PERSONAL"),
                  "ats": ("Auto-Confirmation", "NO_REPLY"), "scam": ("Suspicious", "SUSPICIOUS"),
                  "newsletter": ("Newsletter", "NO_REPLY")}
        for key, (cat, group) in expect.items():
            r = self.cat(key)
            self.assertEqual((r["category"], r["tone_group"]), (cat, group), f"{key}: {r['reasons']}")

    def test_unknown_goes_to_llm_and_defaults_professional(self):
        r = categorize.classify_one({"from": "Alex <alex@somecompany.io>", "subject": "Quick question", "body": "Can we talk tomorrow?"})
        self.assertTrue(r["needs_llm"])
        self.assertEqual(r["tone_group"], "PROFESSIONAL")
        r.update(llm_category="Friend", llm_confidence=0.6)
        out = categorize.resolve([r])[0]
        self.assertEqual(out["tone_group"], "PROFESSIONAL")
        self.assertTrue(out["category_uncertain"])

    def test_company_domain_personal_needs_memory(self):
        r = categorize.classify_one({"from": "Alex <alex@somecompany.io>", "subject": "hi", "body": "see you"})
        r.update(llm_category="Friend", llm_confidence=0.9)
        self.assertEqual(categorize.resolve([r])[0]["tone_group"], "PROFESSIONAL")

    def test_memory_lock_and_scam_override(self):
        M.write({"name": "Alex", "emails": ["alex@somecompany.io"], "category": "Friend", "tone_group": "PERSONAL",
                 "category_confirmed": True, "notes": [], "log": []})
        r = categorize.classify_one({"from": "Alex <alex@somecompany.io>", "subject": "re: interview", "body": "lol"})
        self.assertEqual((r["category"], r["rule_hit"]), ("Friend", "memory_lock"))
        r = categorize.classify_one({"from": "Alex <alex@somecompany.io>", "subject": "x", "body": "buy gift cards for me"})
        self.assertEqual(r["category"], "Suspicious")


class TestToneGuard(unittest.TestCase):
    def pkt(self, **kw):
        base = {"to": "priya.shah@acmecorp.com", "recipient_tone_group": "PROFESSIONAL", "category": "HR/Recruiter",
                "domain_type": "company", "draft": PRO_DRAFT, "attachments": []}
        base.update(kw)
        return base

    def codes(self, r):
        return {f["code"] for f in r["failures"]}

    def test_pro_ok(self):
        self.assertTrue(check(self.pkt())["pass"])

    def test_friendly_to_professional_blocked(self):
        r = check(self.pkt(draft=FRIEND_DRAFT + " 😀"))
        self.assertFalse(r["pass"])
        self.assertTrue({"EMOJI", "SLANG", "CASUAL_SIGNOFF"} <= self.codes(r), r)

    def test_formal_to_personal_blocked(self):
        draft = "Hi Rahul,\n\nPlease find attached my resume for the position.\n\nBest regards,\nAlex\nlinkedin.com/in/alexmorgan | 555-555-0100"
        r = check({"to": "rahul.k88@gmail.com", "recipient_tone_group": "PERSONAL", "category": "Friend",
                   "domain_type": "free", "draft": draft, "attachments": ["Alex_resume.pdf"]})
        self.assertTrue({"PRO_SIGNATURE_TO_PERSONAL", "RESUME_TO_PERSONAL", "ATTACH_LANGUAGE_TO_PERSONAL", "JOB_LANGUAGE_TO_PERSONAL"} <= self.codes(r), r)

    def test_friendly_to_personal_ok(self):
        r = check({"to": "rahul.k88@gmail.com", "recipient_tone_group": "PERSONAL", "category": "Friend",
                   "domain_type": "free", "draft": FRIEND_DRAFT})
        self.assertTrue(r["pass"], r)

    def test_mismatch_placeholder_noreply(self):
        self.assertIn("TONE_GROUP_MISMATCH", self.codes(check(self.pkt(draft_tone_group="PERSONAL"))))
        self.assertIn("PLACEHOLDER", self.codes(check(self.pkt(draft=PRO_DRAFT + "\n[PHONE]"))))
        self.assertIn("NO_REPLY_ADDRESS", self.codes(check(self.pkt(to="no-reply@greenhouse.io"))))
        self.assertIn("ATTACHMENT_MISSING", self.codes(check(self.pkt(draft="Hi, please find attached my resume. Best, B"))))


class TestJudge(unittest.TestCase):
    def setUp(self):
        self.cfg = {k: dict(v) for k, v in J.DEFAULTS.items()}

    def pkt(self, **kw):
        base = {"to": "priya.shah@acmecorp.com", "recipient_tone_group": "PROFESSIONAL", "category": "HR/Recruiter",
                "domain_type": "company", "draft": PRO_DRAFT, "attachments": [], "attempt": 1,
                "known_contact": True, "mode": "interactive", "review": dict(GOOD_REVIEW)}
        base.update(kw)
        return base

    def test_wrong_regenerates_then_asks(self):
        r = J.judge(self.pkt(draft=FRIEND_DRAFT), self.cfg)
        self.assertEqual((r["verdict"], r["next_action"]), ("WRONG", "REGENERATE"))
        self.assertIn("SLANG", r["feedback"])
        r = J.judge(self.pkt(draft=FRIEND_DRAFT, attempt=3), self.cfg)
        self.assertEqual((r["verdict"], r["next_action"]), ("NOT_CLEAR", "ASK_APPROVAL"))

    def test_ungrounded_facts_are_wrong(self):
        r = J.judge(self.pkt(review={**GOOD_REVIEW, "facts_grounded": False}), self.cfg)
        self.assertEqual(r["verdict"], "WRONG")

    def test_not_clear_asks(self):
        for kw in ({"review": {**GOOD_REVIEW, "clear": False}}, {"draft": PRO_DRAFT + " [DATE]"}, {"category_uncertain": True}, {"review": None}):
            self.assertEqual(J.judge(self.pkt(**kw), self.cfg)["next_action"], "ASK_APPROVAL", kw)

    def test_right_and_clear_respects_gate(self):
        r = J.judge(self.pkt(), self.cfg)  # auto_send disabled by default
        self.assertEqual((r["verdict"], r["next_action"]), ("RIGHT_AND_CLEAR", "ASK_APPROVAL"))
        self.cfg["auto_send"]["enabled"] = True
        self.assertEqual(J.judge(self.pkt(), self.cfg)["next_action"], "SEND")
        self.assertEqual(J.judge(self.pkt(mode="scheduled"), self.cfg)["next_action"], "ASK_APPROVAL")
        self.assertEqual(J.judge(self.pkt(known_contact=False), self.cfg)["next_action"], "ASK_APPROVAL")
        self.assertEqual(J.judge(self.pkt(category="Complaint"), self.cfg)["next_action"], "ASK_APPROVAL")

    def test_blocked(self):
        r = J.judge(self.pkt(category="Suspicious", recipient_tone_group="SUSPICIOUS"), self.cfg)
        self.assertEqual((r["verdict"], r["next_action"]), ("BLOCKED", "DISCARD"))


class TestMemory(TempMemory):
    def test_migrate_note_recategorize(self):
        M.LEGACY.write_text(
            "# Contacts\n\n## Jane Doe - Acme (jane@acme.com)\n- Category: HR/Recruiter. Tone: professional.\n- Follow-up: send resume.\n\n"
            "## Bob (bob@gmail.com)\n- Category: Friend (assumed from casual style; confirm). Tone: casual.\n", encoding="utf-8")
        M.migrate()
        M.migrate()  # idempotent
        self.assertEqual(len(M.all_contacts()), 2)
        jane = M.find("jane@acme.com")
        self.assertEqual((jane["category"], jane["category_confirmed"], jane["next_step"]), ("HR/Recruiter", True, "send resume."))
        self.assertFalse(M.find("bob@gmail.com")["category_confirmed"])
        jane["log"].append("2026-12-04 | Jane | sent resume | next: wait")
        ok, _ = M.write(jane)
        self.assertTrue(ok)
        self.assertEqual(len(M.find("JANE@acme.com")["log"]), 2)
        self.assertTrue(M.INDEX.exists())


if __name__ == "__main__":
    unittest.main()
