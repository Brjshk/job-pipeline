"""Outcomes, lanes, application matching and the pipeline send gate. All mail and companies here are made up."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import judge as J  # noqa: E402
import memory_store as M  # noqa: E402
import pipeline_link as P  # noqa: E402

APPS = [{"company": "Contoso", "role": "Senior Machine Learning Engineer, Search", "date": "2026-01-08", "ats": "82%", "url": ""},
        {"company": "Fabrikam", "role": "Senior Solutions Architect", "date": "2026-01-01", "ats": "70%", "url": "https://x/JR2000001"},
        {"company": "Fabrikam", "role": "Senior Research Scientist", "date": "2026-01-02", "ats": "75%", "url": "https://x/JR2000002"}]
# id: (from, subject, snippet, outcome, lane)
MAIL = {
    "reject": ("Fabrikam HR <fabrikam@myworkday.com>", "Thank you from Fabrikam", "We have reviewed your application and have decided not to move forward for JR2000002 Senior Research Scientist.", "REJECTION", "LOG"),
    "cut": ("no-reply@fabrikam.com", "Thank you from Fabrikam", "Thank you for the time you put into your application. After careful consideration, the hiring team has decided to", "NEEDS_BODY", "FETCH_BODY"),
    "link": ("Contoso Hiring Team <no-reply@ashbyhq.com>", "Reminder: Submit Your Availability", "Please share your availability so we can schedule your meeting with Contoso using the link below.", "INTERVIEW", "NEEDS_YOU"),
    "person": ("Ann Lee <ann.lee@contoso.com>", "Interview: Senior Machine Learning Engineer, Search", "Could you share your availability this week?", "INTERVIEW", "DRAFT_REPLY"),
    "test": ("Fabrikam via Codility <robot@codility.com>", "Fabrikam invites you to complete a Codility assessment", "Please complete the assessment linked below.", "ASSESSMENT", "NEEDS_YOU"),
    "offer": ("Bo Kim <bo.kim@contoso.com>", "Good news", "We are pleased to extend you an offer for the position.", "OFFER", "NEEDS_YOU"),
    "receipt": ("no-reply@us.greenhouse-mail.io", "Thank you for applying to Contoso", "Your application has been received and we will review it shortly.", "CONFIRMATION", "LOG"),
    "scam": ("HR Team <hr.jobs@gmail.com>", "You are hired", "Send your SSN and bank account, then move to Telegram.", "NONE", "FLAG"),
}


def item(key, **kw):
    sender, subject, snippet, *_ = MAIL[key]
    return {"id": key, "from": sender, "subject": subject, "snippet": snippet, **kw}


class Base(unittest.TestCase):
    def setUp(self):  # real contact memory must not influence (or be touched by) the tests
        self.saved = M.CONTACTS_DIR, P.STORE
        self.tmp = tempfile.TemporaryDirectory()
        M.CONTACTS_DIR, P.STORE = Path(self.tmp.name) / "contacts", Path(self.tmp.name) / "outcomes.json"

    def tearDown(self):
        M.CONTACTS_DIR, P.STORE = self.saved
        self.tmp.cleanup()


class TestTriage(Base):
    def test_outcome_and_lane(self):
        for r in P.triage([item(k) for k in MAIL], APPS):
            self.assertEqual((r["outcome"], r["lane"]), MAIL[r["id"]][3:], r["id"])

    def test_answered_or_drafted_threads_get_no_second_reply(self):
        self.assertEqual(P.triage([item("person", last_from_me=True)], APPS)[0]["lane"], "LOG")
        self.assertEqual(P.triage([item("person", has_draft=True)], APPS)[0]["lane"], "NEEDS_YOU")

    def test_match_by_requisition_and_role(self):
        reject, person = P.triage([item("reject"), item("person")], APPS)
        self.assertEqual(reject["application"]["role"], "Senior Research Scientist")
        self.assertEqual((person["application"]["company"], person["match"]), ("Contoso", "company+role"))

    def test_unclear_role_is_not_guessed(self):
        a, how = P.match({"sender_name": "Fabrikam HR", "sender_email": "fabrikam@myworkday.com", "subject": "Update", "snippet": "hi"}, APPS)
        self.assertEqual((how, a["role"]), ("company only", "one of 2 roles"))

    def test_record_is_idempotent_and_rejection_closes(self):
        t = P.triage([item("person", internalDate="1796923358000")], APPS)
        self.assertEqual((len(P.record(t)), len(P.record(t))), (1, 0))
        self.assertEqual(len(P.active(P.load_store())), 1)
        P.record(P.triage([item("person", internalDate="1796999999000") | {"id": "later", "snippet": "We are not moving forward with your application."}], APPS))
        self.assertEqual(P.active(P.load_store()), [])


class TestPipelineGate(unittest.TestCase):
    def test_pipeline_mode_never_sends(self):
        p = {"to": "ann.lee@contoso.com", "recipient_tone_group": "PROFESSIONAL", "category": "Interview", "domain_type": "company",
             "known_contact": True, "mode": "pipeline", "draft": "Hi Ann,\n\nTuesday at 1 PM works for me.\n\nBest regards,\nAlex",
             "review": {"answers_question": True, "facts_grounded": True, "clear": True}}
        cfg = {k: dict(v) for k, v in J.DEFAULTS.items()}
        cfg["auto_send"]["enabled"] = True
        self.assertEqual(J.judge(p, cfg)["next_action"], "ASK_APPROVAL")


if __name__ == "__main__":
    unittest.main()
