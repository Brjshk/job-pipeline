#!/usr/bin/env python
"""Deterministic tone guardrail. It is the code half of the Judge step, and it runs again just before every send.

Friendly never goes to professionals, and the reverse. Exit code 1 means BLOCK.

Input (file path or '-' for stdin), one packet or a list:
  {
    "to": "jane@acme.com",
    "recipient_tone_group": "PROFESSIONAL",   # from categorize.py / memory
    "draft_tone_group": "PROFESSIONAL",       # the group the draft was written for (defaults to recipient's)
    "category": "HR/Recruiter",
    "category_confirmed": false,              # memory confirms the category
    "domain_type": "company",                 # from categorize.py
    "subject": "Re: ...",
    "draft": "Hi Jane, ...",
    "attachments": ["resume.pdf"]
  }
Output: {"pass": bool, "failures": [{"code", "kind", "detail"}], "warnings": [...]}
  kind = "fix"   -> Claude can repair it by rewriting (the Judge's "Wrong" path)
         "user"  -> needs you (placeholder to fill, category to confirm): the "Not clear" path
         "hard"  -> never send (suspicious, no-reply address, no-reply category)
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rules as R  # noqa: E402


def check(p):
    draft = p.get("draft") or ""
    recipient = p.get("recipient_tone_group") or R.CATEGORY_GROUP.get(p.get("category"), R.PROFESSIONAL)
    written_for = p.get("draft_tone_group") or recipient
    to = (p.get("to") or "").lower()
    dtype = p.get("domain_type") or R.domain_type(to)
    attachments = p.get("attachments") or []
    fails, warns = [], []

    def fail(code, kind, detail):
        fails.append({"code": code, "kind": kind, "detail": detail})

    # --- hard blocks --------------------------------------------------------
    if recipient == R.SUSPICIOUS or p.get("category") == "Suspicious":
        fail("SUSPICIOUS", "hard", "suspicious email: no reply is ever sent")
    if recipient == R.NO_REPLY:
        fail("NO_REPLY_CATEGORY", "hard", f"category {p.get('category')} gets no reply")
    if dtype == "noreply" or R.NOREPLY_LOCAL.match(to.split("@")[0] if "@" in to else ""):
        fail("NO_REPLY_ADDRESS", "hard", f"{to} is a no-reply address")
    if not to or "@" not in to:
        fail("NO_RECIPIENT", "hard", "missing or invalid recipient address")
    if not draft.strip():
        fail("EMPTY_DRAFT", "fix", "draft is empty")

    # --- needs the user -----------------------------------------------------
    ph = sorted(set(R.PLACEHOLDER.findall(draft)))
    if ph:
        fail("PLACEHOLDER", "user", f"fill in {', '.join(ph)} first")
    if recipient == R.PERSONAL and dtype == "company" and not p.get("category_confirmed"):
        fail("COMPANY_DOMAIN_PERSONAL", "user", f"{to} is a company address but the category is PERSONAL; confirm the person is a friend/family")

    # --- tone group must match ---------------------------------------------
    if written_for != recipient and recipient in (R.PROFESSIONAL, R.PERSONAL):
        fail("TONE_GROUP_MISMATCH", "fix", f"draft written as {written_for} but recipient is {recipient}")

    body_lines = draft.strip().splitlines()
    tail = "\n".join(body_lines[-4:])

    if recipient == R.PROFESSIONAL:
        if R.EMOJI.search(draft) or R.EMOTICON.search(draft):
            fail("EMOJI", "fix", "emoji/emoticon in a professional reply")
        slang = R.found(R.SLANG, draft)
        if slang:
            fail("SLANG", "fix", f"casual words: {slang[:4]}")
        signoff = R.any_match(R.CASUAL_SIGNOFF, tail)
        if signoff:
            fail("CASUAL_SIGNOFF", "fix", "casual sign-off (Love/Hugs/Talk soon...)")
        if dtype == "free":
            warns.append("free-mail recipient in a PROFESSIONAL category: kept professional")

    if recipient == R.PERSONAL:
        sig = R.found(R.PRO_SIGNATURE, tail)
        if sig:
            fail("PRO_SIGNATURE_TO_PERSONAL", "fix", "professional signature block (phone/LinkedIn) to a friend/family")
        if attachments and any(re.search(r"resume|cv", a, re.I) for a in attachments):
            fail("RESUME_TO_PERSONAL", "fix", "resume attached to a personal reply")
        if R.any_match(R.ATTACH_LANGUAGE, draft):
            fail("ATTACH_LANGUAGE_TO_PERSONAL", "fix", "'please find attached' / resume language to a friend/family")
        job = R.found(R.JOB_LANGUAGE, draft)
        if job:
            fail("JOB_LANGUAGE_TO_PERSONAL", "fix", f"job language: {job[:3]}")

    # --- general writing rules (AGENT.md) ----------------------------------
    robotic = R.found(R.ROBOTIC_PHRASES, draft)
    if robotic:
        fail("ROBOTIC_PHRASE", "fix", f"robotic phrasing: {robotic[:3]}")
    if R.any_match([r"please find (attached|enclosed)", r"i('ve| have) attached", r"\battached (is|are)\b"], draft) and not attachments:
        fail("ATTACHMENT_MISSING", "fix", "draft says something is attached but nothing is attached")

    return {"pass": not fails, "failures": fails, "warnings": warns}


def main():
    data = R.read_json_arg(sys.argv[1] if len(sys.argv) > 1 else "-")
    packets = data if isinstance(data, list) else [data]
    results = [dict(id=p.get("id"), **check(p)) for p in packets]
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(results if isinstance(data, list) else results[0], indent=2, ensure_ascii=False))
    sys.exit(0 if all(r["pass"] for r in results) else 1)


if __name__ == "__main__":
    main()
