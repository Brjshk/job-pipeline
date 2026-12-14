"""Offline checks that generated resumes can only contain approved facts. Run: python test_resumes.py
No API call. Builds resumes into a temporary folder from made-up postings, including hostile ones."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import generate_resumes as G  # noqa: E402
import tailor_resume as T  # noqa: E402

with open(G.FACTS, encoding="utf8") as f:
    FACTS = json.load(f)
BAIT = ["autonomous driving", "object detection", "cost management", "vendor evaluation", "HIPAA", "Salesforce",
        "knowledge graphs", "robotics"]
JD = ("We need an engineer for autonomous driving and object detection. Requirements: Python, LangGraph, MCP, "
      "Amazon Web Services, cost management, vendor evaluation, HIPAA, Salesforce, knowledge graphs, robotics, "
      "Kubernetes and LLM evaluation. You will build AI agents on our platform. ") * 2
APPROVED = list(FACTS["openers"].values()) + [v["text"] for v in FACTS["sentences"].values()] + \
    list(FACTS["closers"].values())
SKILLS = {i for row in FACTS["skills"].values() for i in row}


def spec(choice, title="Staff AI Engineer (Remote)"):
    return G.build_spec(FACTS, {"file": "x", "title": title, "jd": JD}, choice, G.layout_boxes())


class Truthful(unittest.TestCase):
    def check(self, s):
        rest = s["summary"]
        for sentence in APPROVED:
            rest = rest.replace(sentence, " ")
        hands = re.search(r"Hands-on with (.+?)\.(?= |$)", rest)
        if hands:
            short = {re.sub(r"\s*\(.*?\)", "", i) for i in SKILLS}
            for name in re.split(r", | and (?=[A-Z])", hands.group(1)):
                self.assertIn(name, short, "unapproved skill in summary")
            rest = rest.replace(hands.group(0), " ")
        self.assertEqual(rest.strip(), "", "summary has text that is not an approved fact")
        for _, items in s["skills"]:
            for item in items.split(", "):
                self.assertIn(item, SKILLS)
        for bait in BAIT:
            body = s["summary"] + " " + " ".join(i for _, i in s["skills"])
            self.assertNotIn(bait.lower(), body.lower())
        self.assertLess(len(s["summary"].split()), T.MAX_SUMMARY_WORDS)

    def test_model_cannot_inject_text(self):
        s = spec({"keywords": BAIT, "opener": "I invented self-driving cars",
                  "sentences": ["Led a robotics team", "eval_suite"],
                  "summary": "Expert in autonomous driving", "skills": [["X", "Salesforce"]]})
        self.check(s)
        for bait in ("autonomous driving", "HIPAA", "Salesforce", "robotics"):
            self.assertIn(bait, s["gaps"])

    def test_exact_synonyms_count_loose_ones_do_not(self):
        s = spec({"keywords": ["MCP", "Amazon Web Services", "LLM evaluation", "object detection"],
                  "opener": "agentic", "sentences": list(FACTS["sentences"])[:5]})
        self.check(s)
        self.assertEqual(s["gaps"], ["object detection"])

    def test_keywords_not_in_posting_are_ignored(self):
        s = spec({"keywords": ["quantum computing", "Python", "LangGraph", "Kubernetes", "MCP"],
                  "opener": "ml", "sentences": ["serving"]})
        self.assertNotIn("quantum computing", s["keywords"])

    def test_end_to_end_offline(self):
        with tempfile.TemporaryDirectory() as d:
            jobs = os.path.join(d, "jobs.json")
            with open(jobs, "w", encoding="utf8") as f:
                json.dump([{"company": "Acme", "title": t, "jd": JD} for t in
                           ("Staff AI Engineer", "Senior Machine Learning Engineer, Perception Platform and Very "
                            "Long Title Words That Cannot Possibly Fit On A Single Headline Line (Remote)")], f)
            p = subprocess.run([sys.executable, os.path.join(HERE, "generate_resumes.py"), "--jobs", jobs,
                                "--out", os.path.join(d, "out"), "--offline"], capture_output=True, text=True,
                               encoding="utf8", errors="replace")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("2/2 resumes built", p.stdout)

    def test_builder_rejects_unlisted_skill(self):
        self.assertEqual(T.unapproved_skills(["Python", "Salesforce"]), ["Salesforce"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
