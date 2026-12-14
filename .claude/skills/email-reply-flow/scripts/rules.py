"""Shared, deterministic rules for the email reply flow.

Used by categorize.py (step: Pick Tone) and tone_guard.py / judge.py (step: Judge).
Keep every list here so the categorizer and the guard can never disagree.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import workspace as W  # noqa: E402

AGENT_DIR = Path(W.EMAIL)  # contact memory and logs live in data/email
CONFIG_PATH = Path(W.EMAIL_CONFIG)

PROFESSIONAL, PERSONAL, NO_REPLY, SUSPICIOUS = "PROFESSIONAL", "PERSONAL", "NO_REPLY", "SUSPICIOUS"

CATEGORY_GROUP = {
    "HR/Recruiter": PROFESSIONAL,
    "Hiring Manager": PROFESSIONAL,
    "Interview": PROFESSIONAL,
    "Business": PROFESSIONAL,
    "Colleague": PROFESSIONAL,
    "Complaint": PROFESSIONAL,
    "Other": PROFESSIONAL,  # unknown senders are treated professionally (safe default)
    "Friend": PERSONAL,
    "Family": PERSONAL,
    "Personal": PERSONAL,
    "Promotional": NO_REPLY,
    "Newsletter": NO_REPLY,
    "Auto-Confirmation": NO_REPLY,
    "Rejection": NO_REPLY,
    "Assessment": NO_REPLY,  # the user takes the test; nothing to answer
    "Offer": PROFESSIONAL,  # never in auto_send.categories: always the user's decision
    "Suspicious": SUSPICIOUS,
}

TONE_FOR_CATEGORY = {
    "HR/Recruiter": "professional, polite, concise",
    "Hiring Manager": "professional, polite, concise",
    "Interview": "professional, polite, concise",
    "Offer": "professional, polite, concise",
    "Business": "neutral, professional",
    "Colleague": "natural, polite",
    "Complaint": "calm, respectful",
    "Other": "professional, polite, concise",
    "Friend": "friendly, casual",
    "Family": "warm, personal",
    "Personal": "friendly, warm",
}

FREE_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com",
    "rediffmail.com", "gmx.com", "zoho.com", "yandex.com",
}

ATS_DOMAINS = (
    "greenhouse.io", "greenhouse-mail.io", "lever.co", "hire.lever.co", "ashbyhq.com",
    "myworkday.com", "myworkdayjobs.com", "icims.com", "smartrecruiters.com",
    "workablemail.com", "workable.com", "jobvite.com", "taleo.net", "successfactors.com",
    "bamboohr.com", "recruitee.com", "breezy.hr", "jazzhr.com", "eightfold.ai", "gem.com",
    "paradox.ai", "avature.net", "dover.com", "rippling.com",
)

NOREPLY_LOCAL = re.compile(r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|mailer[-_.]?daemon|alerts?|bounce|news(letter)?|marketing|updates?)\b", re.I)

# Anywhere in the address: jobs-noreply@linkedin.com, x-jobnotification@noreply.jobs2web.com, jobalerts@...
NOREPLY_ANY = re.compile(r"(^|[-_.])(no[-_.]?reply|do[-_.]?not[-_.]?reply)\b|^job[-_.]?alerts?\b|job[-_.]?notifications?\b", re.I)
NOREPLY_DOMAIN = re.compile(r"(^|\.)(no-?reply|do-?not-?reply)\.", re.I)

# Mass-mailed product pitches. "Any" hits count only next to an unsubscribe line; CANDIDATE_PITCH is aimed at job seekers.
CANDIDATE_PITCH = [r"feeling nervous", r"\b(can|will) help you (feel more prepared|prepare|ace|land|pass|crack)\b", r"get your job offer",
                   r"answers? (to the interviewer|during your interview)", r"\bstealth mode\b",
                   r"time you already spend online", r"\bpays? (panel )?members\b"]
AD_WORDS = CANDIDATE_PITCH + [r"\bfree (demo|trial)\b", r"\bdownload .{0,30}\b(macos|windows|app)\b", r"lower-cost plans", r"\b(upgrade|subscribe) (now|today|to)\b"]
UNSUBSCRIBE = r"\bunsubscribe\b|stop receiving .{0,40}emails"


def is_ad(text):
    pitch, words = len(all_matches(CANDIDATE_PITCH, text)), len(all_matches(AD_WORDS, text))
    return pitch >= 2 or (words >= 2 and bool(re.search(UNSUBSCRIBE, text, re.I)))


SUSPICIOUS_PATTERNS = [
    r"\bssn\b", r"social security number", r"gift ?cards?", r"wire (the )?(money|funds)",
    r"(move|transfer|release|wire) (the |these |your )?funds?\b", r"funds? (will be|which .{0,20}be) wired", r"non[- ]?residents? (online )?account",
    r"bank (account|details|login)", r"routing number", r"(move|continue|chat) (to|on) (telegram|whatsapp|signal)",
    r"telegram", r"crypto(currency)? (payment|wallet)", r"check (to|for) (purchase|buy) (equipment|supplies)",
    r"send (us )?your (password|otp|verification code)", r"processing fee", r"pay (a|the) (fee|deposit) to (start|begin)",
]

AUTO_CONFIRM_PATTERNS = [
    r"thank(s| you) for (applying|your application|your interest in)", r"we('ve| have)? received your application",
    r"application (has been )?(received|submitted)", r"your application (to|for) .* (was|has been) (received|submitted)",
    r"welcome to (our|the) .{0,40}talent community",
    r"this is an automated (message|email)", r"please do not reply to this (email|message)",
]

NEWSLETTER_PATTERNS = [r"\bunsubscribe\b", r"view (this email )?in (your )?browser", r"manage (your )?(email )?preferences", r"\bweekly digest\b", r"\bnewsletter\b"]
PROMO_PATTERNS = [r"\b\d{1,2}% off\b", r"\blimited time\b", r"\bsale\b", r"\bpromo code\b", r"\bdeal(s)? (of|for)\b", r"\bfree shipping\b"]

INTERVIEW_WORDS = [r"\binterview", r"\bonsite\b", r"\bon-site\b", r"phone screen", r"\bschedul", r"availability", r"time slots?", r"calendar invite", r"\bpanel\b", r"technical screen"]
RECRUITER_WORDS = [r"\brecruit", r"\bopportunit", r"\brole\b", r"\bposition\b", r"\bopening\b", r"\bresume\b", r"\bcandidate", r"\bsourc", r"\btalent\b", r"job description", r"\bcompensation\b", r"screening questions?"]
HIRING_MANAGER_WORDS = [r"hiring manager", r"\bmy team\b", r"\bour team\b", r"i lead\b", r"i manage\b"]
BUSINESS_WORDS = [r"\binvoice\b", r"\border\b", r"\breservation\b", r"\bbooking\b", r"\bsupport\b", r"\bticket\b", r"\bdispute\b", r"\brefund\b", r"\baccount\b", r"\bpayment\b", r"\bcontract\b"]
COMPLAINT_WORDS = [r"\bcomplain", r"\bdisappointed\b", r"\bunacceptable\b", r"\bnot happy\b", r"\bescalat", r"\bdispute\b"]
COLLEAGUE_WORDS = [r"\bstandup\b", r"\bsprint\b", r"\bPR\b", r"pull request", r"\bdeploy", r"\bteam meeting\b", r"\bsync\b"]
FAMILY_WORDS = [r"\bmom\b", r"\bmum\b", r"\bdad\b", r"\bpapa\b", r"\bmummy\b", r"\bbeta\b", r"\bbhaiya\b", r"\bdidi\b", r"\bchacha\b", r"\bfamily\b", r"\blove you\b", r"\bgrandma\b", r"\bgrandpa\b", r"\bnani\b", r"\bdadi\b", r"\bsis\b", r"\bbro\b(?!ker)"]
CASUAL_WORDS = [r"\bhey\b", r"\bdude\b", r"\bbuddy\b", r"\blol\b", r"\bhaha", r"\byaar\b", r"\bwanna\b", r"\bgonna\b", r"\bparty\b", r"\bhang ?out\b", r"\bcatch up\b", r"\bbeers?\b", r"\bfree tomorrow\b", r"\bwhat'?s up\b", r"\bsup\b"]

# --- guard-only lists -------------------------------------------------------
SLANG = [r"\bhey (buddy|man|bro|dude)\b", r"\bbro\b", r"\blol\b", r"\bhaha+\b", r"\bdude\b", r"\byaar\b", r"\bgonna\b", r"\bwanna\b", r"\bya know\b", r"\bomg\b", r"\bbtw\b", r"\bthx\b", r"\bu\b", r"\bur\b", r"\bcool cool\b", r"\bno worries mate\b"]
CASUAL_SIGNOFF = [r"(^|[.!?]\s+)(love|lots of love|hugs|xoxo|cheers mate|talk soon|ttyl|later|peace|take care bro)(?=\W*$)", r"^\s*(love|hugs|xoxo)\s*,?\s*\n"]
ROBOTIC_PHRASES = [r"i hope this (email|message) finds you well", r"as an ai\b", r"i am writing to inform you", r"please do not hesitate to", r"kindly revert", r"per my last email", r"i trust this (email|message)"]
PRO_SIGNATURE = [r"linkedin\.com/in/", r"(?<!\d)\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)", r"\b(phone|mobile|cell)\s*:"]
ATTACH_LANGUAGE = [r"please find (attached|enclosed)", r"i('ve| have) attached", r"attached (is|are) my", r"\bmy (updated )?resume\b", r"\bcv\b"]
JOB_LANGUAGE = [r"\bresume\b", r"\bposition\b", r"\bcandidacy\b", r"\bjob (opening|description)\b", r"\bhiring\b", r"\binterview process\b", r"\bcompensation\b"]
PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9 _/\-]{2,}\]")
EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF\U0001F900-\U0001F9FF❤♥☺☹]"
)
EMOTICON = re.compile(r"(?<!\w)(:\)|:-\)|:D|;\)|:P|<3|xD)(?!\w)")


def any_match(patterns, text):
    """Return the first pattern (as written) that matches text, else None."""
    for p in patterns:
        if re.search(p, text, re.I | re.M):
            return p
    return None


def all_matches(patterns, text):
    return [p for p in patterns if re.search(p, text, re.I | re.M)]


def found(patterns, text):
    """The actual words matched (for readable reasons), deduped, in order."""
    out = []
    for p in patterns:
        m = re.search(p, text, re.I | re.M)
        if m and m.group(0).strip() not in out:
            out.append(m.group(0).strip())
    return out


def parse_address(raw):
    """'Jane Doe <jane@acme.com>' -> ('Jane Doe', 'jane@acme.com')."""
    raw = (raw or "").strip()
    m = re.match(r'^\s*"?([^"<]*?)"?\s*<([^>]+)>\s*$', raw)
    if m:
        return m.group(1).strip(), m.group(2).strip().lower()
    if "@" in raw:
        return "", raw.lower()
    return raw, ""


def domain_type(email):
    """company | free | ats | noreply | unknown."""
    if not email or "@" not in email:
        return "unknown"
    local, domain = email.split("@", 1)
    if NOREPLY_LOCAL.match(local):
        return "noreply"
    if NOREPLY_ANY.search(local) or NOREPLY_DOMAIN.search(domain):
        return "noreply"
    if any(domain == d or domain.endswith("." + d) for d in ATS_DOMAINS):
        return "ats"
    if domain in FREE_MAIL:
        return "free"
    return "company"


def load_config():
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {}


def read_json_arg(arg):
    """Read JSON from a file path, or from stdin when arg is '-' or None."""
    import sys
    if arg in (None, "-"):
        return json.loads(sys.stdin.read())
    return json.loads(Path(arg).read_text(encoding="utf-8"))
