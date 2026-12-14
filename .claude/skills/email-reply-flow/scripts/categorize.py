#!/usr/bin/env python
"""Step 2 of the flow, "Pick Tone": Sender -> Category -> Memory -> Tone.

Input : JSON list of {id, from, subject, snippet|body} (file path, or '-' for stdin)
Output: same list, each item gaining
  sender_name, sender_email, domain_type, category, tone_group, tone, confidence,
  rule_hit, reasons, needs_llm, replyable, memory (contact summary or null)

Decision order (first match wins):
  1. Memory lock   - contact is in memory with category_confirmed: true
  2. Hard rules    - scams -> SUSPICIOUS; no-reply / ATS auto-confirmations / unsubscribe footers -> NO_REPLY
  3. Domain + keywords - company domain + work words -> PROFESSIONAL; free mail + casual/family words -> PERSONAL
  4. Otherwise needs_llm: Claude decides. If Claude's confidence < 0.75, use PROFESSIONAL and mark uncertain
     (apply that with `categorize.py resolve`).

  categorize.py classify <emails.json|->
  categorize.py resolve  <items_with_llm_answers.json|->   # items carry llm_category + llm_confidence
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import outcomes as O  # noqa: E402
import rules as R  # noqa: E402
import memory_store  # noqa: E402

MIN_CONF = 0.75


def _finish(item, category, confidence, rule_hit, reasons, needs_llm=False):
    group = R.CATEGORY_GROUP.get(category, R.PROFESSIONAL)
    item.update(
        category=category,
        tone_group=group,
        tone=R.TONE_FOR_CATEGORY.get(category, "none (no reply)"),
        confidence=round(confidence, 2),
        rule_hit=rule_hit,
        reasons=reasons,
        needs_llm=needs_llm,
        category_uncertain=needs_llm or confidence < MIN_CONF,
    )
    return item


def classify_one(item):
    name, email = R.parse_address(item.get("from", ""))
    dtype = R.domain_type(email)
    subject = item.get("subject", "") or ""
    body = item.get("body") or item.get("snippet") or ""
    text = O.html.unescape(f"{subject}\n{body}")
    item["outcome"], item["outcome_match"] = O.outcome(email, dtype, subject, body, full_body=bool(item.get("body")))
    item.update(sender_name=name, sender_email=email, domain_type=dtype, replyable=dtype not in ("noreply",))

    contact = memory_store.find(email, name or None)
    item["memory"] = None
    if contact:
        item["memory"] = {k: contact.get(k) for k in ("name", "company", "category", "tone_group", "category_confirmed", "next_step", "file")}
        item["memory"]["recent_log"] = contact.get("log", [])[-3:]
        item["memory"]["notes"] = contact.get("notes", [])

    try:  # "Short note (last talk)" from the Memory sheet
        import sent_tracker
        row = sent_tracker.memory_for(email, name)
    except Exception:  # never block classification on the tracker
        row = None
    if row:
        item["memory"] = {**(item["memory"] or {}), "last_talk": row["last_talk"]}

    # 1. Memory lock -------------------------------------------------------
    if contact and contact.get("category_confirmed") and contact.get("category") in R.CATEGORY_GROUP:
        # Even a known contact can be spoofed: scam patterns still win.
        scam = R.any_match(R.SUSPICIOUS_PATTERNS, text)
        if scam:
            return _finish(item, "Suspicious", 0.95, "suspicious_pattern", [f"matched {scam!r} (overrides memory)"])
        if item["outcome"] == "OFFER":  # an offer from a known recruiter is still the user's call
            return _finish(item, "Offer", 0.95, "outcome_offer", [f"matched {item['outcome_match']!r}"])
        return _finish(item, contact["category"], 0.99, "memory_lock", [f"confirmed in {Path(contact['file']).name}"])

    # 2. Hard rules --------------------------------------------------------
    scam = R.any_match(R.SUSPICIOUS_PATTERNS, text)
    if scam:
        return _finish(item, "Suspicious", 0.95, "suspicious_pattern", [f"matched {scam!r}"])

    if R.is_ad(text):
        return _finish(item, "Promotional", 0.93, "product_ad", ["mass-mailed product pitch"])

    # A verdict on an application beats "thank you for applying" boilerplate (real offers, tests and
    # recruiter replies open with it; 2026-12-14).
    oc = item["outcome"]
    if oc == "REJECTION":
        return _finish(item, "Rejection", 0.95, "outcome_rejection", [f"matched {item['outcome_match']!r}"])
    if oc in ("OFFER", "INTERVIEW", "SCHEDULED", "ASSESSMENT"):
        cat = {"OFFER": "Offer", "INTERVIEW": "Interview", "SCHEDULED": "Interview", "ASSESSMENT": "Assessment"}[oc]
        return _finish(item, cat, 0.92, f"outcome_{oc.lower()}", [f"matched {item['outcome_match']!r}"])

    auto = R.any_match(R.AUTO_CONFIRM_PATTERNS, text) or (oc == "CONFIRMATION" and not O.is_human(email, dtype))
    interview = R.any_match(R.INTERVIEW_WORDS, text)
    if auto and not interview:
        return _finish(item, "Auto-Confirmation", 0.95, "auto_confirmation", [f"matched {auto!r}"])
    if dtype in ("noreply", "ats") and not interview and not R.any_match(R.RECRUITER_WORDS, subject):
        return _finish(item, "Auto-Confirmation" if dtype == "ats" else "Promotional", 0.9, f"{dtype}_sender", [f"{dtype} sender {email}"])
    if R.any_match(R.NEWSLETTER_PATTERNS, text) and not interview:
        promo = R.any_match(R.PROMO_PATTERNS, text)
        cat = "Promotional" if promo else "Newsletter"
        return _finish(item, cat, 0.9, "bulk_mail_footer", ["unsubscribe/bulk footer" + (f", {promo!r}" if promo else "")])

    noise = R.load_config().get("pipeline", {}).get("noise_senders", [])
    if any(email == n or email.endswith(("@" + n, "." + n)) for n in noise) and item["outcome"] == "NONE" \
            and not R.any_match([r"you (have )?received a new message"], text):  # a customer wrote: show it
        return _finish(item, "Promotional", 0.9, "noise_sender", [f"listed noise sender {email}"])

    # 3. Domain + keywords -------------------------------------------------
    reasons = [f"domain_type={dtype}"]
    work = {
        "Interview": R.found(R.INTERVIEW_WORDS, text),
        "Hiring Manager": R.found(R.HIRING_MANAGER_WORDS, text),
        "HR/Recruiter": R.found(R.RECRUITER_WORDS, text),
        "Complaint": R.found(R.COMPLAINT_WORDS, text),
        "Business": R.found(R.BUSINESS_WORDS, text),
        "Colleague": R.found(R.COLLEAGUE_WORDS, text),
    }
    family = R.found(R.FAMILY_WORDS, text)
    casual = R.found(R.CASUAL_WORDS, text)
    hint = contact.get("category") if contact else None  # unconfirmed memory = hint only

    def best_work():
        order = ["Interview", "Hiring Manager", "HR/Recruiter", "Complaint", "Business", "Colleague"]
        scored = [(len(work[c]), -order.index(c), c) for c in order if work[c]]
        return max(scored)[2] if scored else None

    cat = best_work()
    if dtype in ("company", "ats", "noreply") and cat:
        conf = 0.85 + (0.05 if len(work[cat]) > 1 else 0)
        if cat == "Interview" and (work["HR/Recruiter"] or dtype == "ats"):
            conf = 0.92
        reasons.append(f"{cat} words: {work[cat][:3]}")
        if dtype == "noreply":
            reasons.append("sender is no-reply: answer the recruiter/scheduling link instead")
        return _finish(item, cat, conf, "domain_keywords", reasons)

    if dtype == "free":
        if family and not cat:
            return _finish(item, "Family", 0.8 + (0.1 if hint == "Family" else 0), "free_mail_family", reasons + [f"family words: {family[:3]}"])
        if casual and not cat:
            return _finish(item, "Friend", 0.78 + (0.1 if hint in ("Friend", "Personal") else 0), "free_mail_casual", reasons + [f"casual words: {casual[:3]}"])
        if cat in ("Interview", "HR/Recruiter", "Hiring Manager") and len(work[cat]) >= 2:
            # many recruiters use Gmail; stays professional
            return _finish(item, cat, 0.8, "free_mail_work_words", reasons + [f"{cat} words: {work[cat][:3]}"])

    if dtype == "company" and (family or casual) and not cat:
        reasons.append("casual words from a company domain: PERSONAL needs a memory-confirmed friend/family")

    # 4. Uncertain: Claude decides, PROFESSIONAL until then ---------------
    if hint:
        reasons.append(f"memory hint (unconfirmed): {hint}")
    return _finish(item, "Other", 0.5, "none", reasons, needs_llm=True)


def resolve(items):
    """Apply Claude's answers for needs_llm items: llm_category + llm_confidence (+ optional llm_reason)."""
    for it in items:
        if not it.get("needs_llm"):
            continue
        cat, conf = it.get("llm_category"), float(it.get("llm_confidence", 0))
        if cat not in R.CATEGORY_GROUP:
            cat, conf = "Other", 0.5
        reasons = it.get("reasons", []) + [f"llm: {cat} @ {conf:.2f} {it.get('llm_reason', '')}".strip()]
        if conf < MIN_CONF and R.CATEGORY_GROUP[cat] != R.SUSPICIOUS:
            # Uncertain -> PROFESSIONAL tone (never friendly to a stranger), and flagged.
            keep = cat if R.CATEGORY_GROUP[cat] == R.PROFESSIONAL else "Other"
            _finish(it, keep, conf, "llm_low_confidence", reasons + ["category uncertain: defaulted to PROFESSIONAL"])
        elif it.get("domain_type") == "company" and R.CATEGORY_GROUP[cat] == R.PERSONAL and not (it.get("memory") or {}).get("category_confirmed"):
            _finish(it, "Other", conf, "llm_company_personal_blocked", reasons + ["company domain + PERSONAL not confirmed by memory: kept PROFESSIONAL"])
        else:
            _finish(it, cat, conf, "llm", reasons)
        it["needs_llm"] = False
        it["category_uncertain"] = conf < MIN_CONF or it["rule_hit"] != "llm"
    return items


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("classify", "resolve"):
        sys.exit(__doc__)
    data = R.read_json_arg(sys.argv[2] if len(sys.argv) > 2 else "-")
    items = data if isinstance(data, list) else [data]
    out = [classify_one(dict(i)) for i in items] if sys.argv[1] == "classify" else resolve(items)
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
