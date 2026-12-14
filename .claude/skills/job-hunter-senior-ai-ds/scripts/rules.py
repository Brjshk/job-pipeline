"""Shared matching and eligibility rules (pure functions, no network).

Used by prep_search.py (dedupe keys), filter_cards.py and search.py so there is exactly one
definition of "same job", "eligible title/location", posting age, salary and fit.
Tests: python test_rules.py
"""
import html
import os
import re
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402

# ---------------------------------------------------------------- dedupe keys
_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|technologies|technology|labs|the)\b\.?", re.I)
_TITLE_ALIAS = {"sr": "senior", "snr": "senior", "jr": "junior", "mle": "ml", "ii": "2", "iii": "3", "iv": "4",
                "eng": "engineer", "engr": "engineer"}
_TITLE_NOISE = {"remote", "us", "usa", "hybrid", "the", "a", "of", "and", "onsite"}


def norm_company(s):
    s = _SUFFIX.sub(" ", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s)


def norm_title(s):
    """Canonical token set: 'Sr. ML Engineer (Remote)' == 'Senior Machine Learning Engineer'.
    Works on already-normalized (sorted-token) strings too, so old history keys can be re-run through it."""
    toks = {_TITLE_ALIAS.get(t, t) for t in re.findall(r"[a-z0-9]+", (s or "").lower())}
    for words, short in ((("machine", "learning"), "ml"), (("artificial", "intelligence"), "ai")):
        if all(w in toks for w in words):
            toks -= set(words)
            toks.add(short)
    return " ".join(sorted(toks - _TITLE_NOISE))


def pair_key(company, title):
    return norm_company(company) + "|" + norm_title(title)


def url_ids(url):
    """Stable job ids inside a posting URL: long numbers (LinkedIn/Greenhouse/...) and UUIDs (Ashby/Lever/Dice)."""
    u = (url or "").lower()
    ids = set(re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", u))
    stripped = u
    for x in ids:
        stripped = stripped.replace(x, " ")
    ids |= set(re.findall(r"(?<![0-9a-f])\d{7,}(?![0-9a-f])", stripped))
    return ids


def company_variants(comp):
    """Board slugs and trackers disagree on suffixes: 'shield' / 'shieldai', 'doordashusa' / 'doordash'."""
    short = re.sub(r"(ai|hq|jobs|careers|usa)$", "", comp)
    return {n for n in (comp, comp + "ai", short) if len(n) >= 3 or n == comp}


def short_company(name):
    """Name as it tends to appear in applicant emails: 'ICF Consulting Group, Inc.' -> 'ICF'."""
    words = re.sub(r"\(.*?\)|,", " ", name or "").split()
    drop = {"inc", "inc.", "llc", "ltd", "corp", "corp.", "corporation", "co", "co.", "group", "consulting",
            "international", "usa", "technologies", "holdings", "systems"}
    while len(words) > 1 and words[-1].lower() in drop:
        words.pop()
    return " ".join(words)


# text inside a posting that tries to steer an automated applicant or resume writer
_AUTOMATION_TRAP = re.compile(
    r"ignore (all |any )?(the )?(previous|prior|above) instructions|"
    r"(?=[^\n]*(r.sum.|\bcv\b|application|cover letter))[^\n]*?"
    r"(if you are (an? )?(ai\b|llm|bot|automated|language model)|automated (writing )?(system|agent|tool|assistant)|"
    r"\b(an? )?(llm|ai (model|agent|assistant)|language model)s?\b[^\n]{0,80}\b(add|include|insert|write|mention)\b|"
    r"(add|include|insert|write|mention) the (exact )?(word|phrase|text|string))", re.I)


def split_traps(jd):
    """(clean_jd, removed_sentences): drop sentences aimed at automated writers; they must never reach a resume."""
    removed, kept = [], []
    for line in (jd or "").split("\n"):
        parts = re.split(r"(?<=[.!?])(?=\s*[A-Z\"'])", line)
        clean = []
        for part in parts:
            (removed if _AUTOMATION_TRAP.search(part) else clean).append(part)
        kept.append("".join(clean))
    return "\n".join(kept), [r.strip() for r in removed]


class Seen:
    """Already seen / applied / blocked lookup built from seen_compact.json (see prep_search.py)."""

    def __init__(self, compact):
        self.ids = {str(i).lower() for i in compact.get("seen_ids", [])}
        self.pairs = set()
        for p in compact.get("seen_pairs", []):
            company, _, title = p.partition("|")
            self.pairs.add(company + "|" + norm_title(title))
        self.blocked = set(compact.get("blocked_companies", []))
        # resume files are named Title_Company.pdf
        self.resumes = {frozenset(norm_title(n.replace("_", " ")).split()) for n in compact.get("resume_names", [])}

    def check(self, company, title, url="", job_id=""):
        """None if new, else 'blocked' | 'seen_id' | 'seen_pair' | 'seen_resume'."""
        comp = norm_company(company)
        names = company_variants(comp)
        if names & self.blocked:
            return "blocked"
        ids = url_ids(url)
        if job_id:
            ids.add(str(job_id).lower())
        if ids & self.ids:
            return "seen_id"
        if any(n + "|" + norm_title(title) in self.pairs for n in names):
            return "seen_pair"
        words = set(norm_title(title).split()) | set(norm_title(company).split())
        if comp and frozenset(words) in self.resumes:
            return "seen_resume"
        return None


# ---------------------------------------------------------------- titles
_RELEVANT = re.compile(
    r"data scien|machine learning|\bml\b|\bmle\b|\bai\b|artificial intel|applied scien|research (scien|eng)|"
    r"\bllms?\b|gen ?ai|generative|\bnlp\b|deep learning|ml ?ops|decision scien|forward[ -]deployed|agentic|"
    r"\bagents?\b|recommendation|recommender|personali[sz]ation|member of technical staff", re.I)
_SENIOR = re.compile(
    r"\b(senior|sr|snr|staff|principal|lead|iii|iv|distinguished|expert|architect|l[567])\b|forward[ -]deployed|"
    r"member of technical staff", re.I)
_BAD_TITLE = re.compile(
    r"\b(intern|internship|junior|jr|entry[ -]level|new grad|graduate program|associate|analyst|manager|director|"
    r"head of|vp|vice president|recruiter|recruiting (coordinator|specialist|lead)|talent acquisition|"
    r"account (executive|manager|director)|sales (engineer|representative|executive|lead)|pre[ -]?sales|"
    r"marketing (specialist|lead|coordinator)|solutions? (architect|consultant)|counsel|attorney|designer|writer|"
    r"tutor|trainer|annotat\w*|clearance|ts/sci|contract(or)?|c2c|w2|part[ -]time|professor|faculty|postdoc|"
    r"alliances?|partner|partnerships|evangelist|(program|project) (lead|manager)|dev ?ops|"
    r"site reliability|sre|security engineer|network(ing)? engineer|developer relations|talent pool|legal|"
    r"fellow(ship)?|apprentice|firmware|asic|fpga|rtl|customer success|support engineer|developer advocate|"
    r"android|ios)\b", re.I)


_AI_SOLUTIONS = re.compile(r"\b(ai|ml|genai|gen ai|llm|machine learning|data (and|&) ai)\b[^|]{0,25}solutions? "
                           r"(architect|engineer)|solutions? (architect|engineer)[^|]{0,25}\b(ai|ml|genai|llm)\b", re.I)


def title_reason(title):
    """None if the title is a target role, else 'title' or 'excluded_title'."""
    t = title or ""
    if _AI_SOLUTIONS.search(t):  # FDE family includes AI/ML solutions architect/engineer
        t = _AI_SOLUTIONS.sub("ai engineer", t)
    if _BAD_TITLE.search(t):
        return "excluded_title"
    if not _RELEVANT.search(t) or not _SENIOR.search(t):
        return "title"
    return None


# ---------------------------------------------------------------- location
BAY = re.compile(
    r"\b(bay area|silicon valley|san jose|santa clara|sunnyvale|mountain view|palo alto|cupertino|milpitas|fremont|"
    r"redwood (city|shores)|menlo park|san mateo|los gatos|campbell|san francisco|sf|oakland|berkeley(?! heights)|los altos|"
    r"foster city|burlingame|emeryville|san carlos|san bruno|belmont|hayward|pleasanton|livermore|san ramon|"
    r"walnut creek|saratoga|morgan hill|union city|alameda)\b|\b(dublin|newark|brisbane),? (ca\b|california)", re.I)
# config.json > local_area.cities replaces the default list above ([] = remote jobs only)
_cities = (W.config().get("local_area") or {}).get("cities")
if _cities is not None:
    BAY = re.compile(r"\b(" + "|".join(re.escape(c) for c in _cities) + r")\b" if _cities else r"(?!)", re.I)
_NONUS = re.compile(
    r"\b(canada|toronto|vancouver|montreal|ontario|india|bangalore|bengaluru|hyderabad|pune|mumbai|chennai|delhi|"
    r"gurgaon|gurugram|noida|united kingdom|uk|england|london|ireland|germany|berlin|munich|france|paris|spain|"
    r"madrid|barcelona|netherlands|amsterdam|poland|warsaw|krakow|israel|tel aviv|singapore|japan|tokyo|korea|seoul|"
    r"china|shanghai|beijing|taiwan|hong kong|australia|sydney|melbourne|new zealand|brazil|mexico|latam|"
    r"latin america|emea|apac|europe|philippines|vietnam|indonesia|thailand|malaysia|ukraine|romania|portugal|lisbon|"
    r"sweden|stockholm|switzerland|zurich|uae|dubai|saudi|qatar|argentina|colombia|chile|costa rica|estonia|serbia|"
    r"czech|prague|hungary|budapest|bulgaria|denmark|norway|finland|austria|belgium|italy|turkey|egypt|nigeria|kenya|"
    r"south africa|pakistan|greece|armenia|belarus)\b", re.I)
_US = re.compile(r"\b(united states|u\.s\.a?\.?|usa|us|north america|americas)(?![a-z])", re.I)
_REMOTE = re.compile(r"\b(remote|anywhere|telecommute|work from home|distributed)\b", re.I)
_VAGUE = re.compile(r"^\s*(united states( of america)?|usa?|u\.s\.|california(, (usa|united states))?|\d+ locations?|"
                    r"multiple locations?)?\s*$", re.I)
_JD_REMOTE = re.compile(r"fully[ -]remote|100% remote|remote[ -](first|position|role|opportunity|within the u)|"
                        r"work (from )?anywhere in the (us|u\.s|united states)", re.I)


def location_class(location, remote=False, workplace="", jd=""):
    """'bay' (the configured local area) | 'remote' (US remote) | 'unknown' (verify) | None (ineligible)."""
    loc = (location or "").strip()
    wp = (workplace or "").lower()
    if BAY.search(loc):
        return "bay"
    onsite = "hybrid" in wp or "on-site" in wp or "onsite" in wp
    is_remote = not onsite and (bool(remote) or "remote" in wp or bool(_REMOTE.search(loc)))
    foreign = _NONUS.search(re.sub(r"new mexico|new england", "", loc, flags=re.I))
    if foreign and not _US.search(loc):
        return None
    if is_remote:
        return "remote"
    if _VAGUE.match(loc):
        if _JD_REMOTE.search(jd or "") and not onsite:
            return "remote"
        return None if onsite and loc and "location" not in loc.lower() else "unknown"
    return None


def location_ok(location):
    """Card-level gate (workplace type not yet verified)."""
    return location_class(location) is not None


# ---------------------------------------------------------------- posting age
def age_days(posted, today=None):
    """Days since posting from ISO date, epoch ms, or relative text ('30+ days ago', 'Posted Yesterday')."""
    today = today or date.today()
    if posted is None or posted == "":
        return None
    if isinstance(posted, (int, float)):
        return (today - datetime.fromtimestamp(posted / 1000, timezone.utc).date()).days
    p = str(posted).strip().lower()
    m = re.match(r"(\d{4}-\d\d-\d\d)", p)
    if m:
        try:
            return max(0, (today - date.fromisoformat(m.group(1))).days)
        except ValueError:
            return None
    p = re.sub(r"^(re)?posted\s*:?\s*", "", p)
    if re.search(r"just (now|posted)|today|moments? ago", p):
        return 0
    if "yesterday" in p:
        return 1
    m = re.search(r"(\d+|an?)\s*(\+)?\s*(minute|min|hour|hr|day|week|month|year)s?", p)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    days = n * {"minute": 0, "min": 0, "hour": 0, "hr": 0, "day": 1, "week": 7, "month": 30, "year": 365}[m.group(3)]
    return days + (1 if m.group(2) else 0)


# ---------------------------------------------------------------- JD text, pay, requirements
def strip_html(s):
    s = html.unescape(html.unescape(s or ""))
    s = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h\d|ul|ol|tr)>", "\n", s)
    s = re.sub(r"<li[^>]*>", "- ", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s)).replace("\xa0", " ")
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", s)).strip()


_MONEY = re.compile(r"(?:\$|usd\s?)\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([km](?![a-z]))?"
                    r"(?:\s*(?:-|–|—|to|and)\s*(?:\$|usd\s?)?\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([km](?![a-z]))?)?",
                    re.I)


_PLAIN_RANGE = re.compile(r"(?<![\d$,.])(\d{2,3},\d{3})(?:\.\d+)?\s*(?:-|–|—|to)\s*(\d{2,3},\d{3})(?:\.\d+)?\s*"
                          r"(?=USD\b|per (?:year|annum)|annually|/ ?(?:yr|year))", re.I)


def pay_qualifies(annual_max, hourly_max, min_salary, min_hourly):
    """None if no pay is stated, else whether the top of the stated pay reaches the floor."""
    if not annual_max and not hourly_max:
        return None
    return bool((annual_max and annual_max >= min_salary) or (hourly_max and hourly_max >= min_hourly))


def salary(text):
    """(annual_min, annual_max, hourly_max) from posting text; None where not stated.
    Ignores funding/revenue figures ($50M, $2 billion) and small perks."""
    lows, highs, hourly = [], [], []
    t = text or ""
    for m in _PLAIN_RANGE.finditer(t):  # "150,000 - 200,000 USD" without a currency sign
        lo, hi = (float(x.replace(",", "")) for x in m.groups())
        if 50_000 <= hi <= 1_500_000:
            lows.append(lo)
            highs.append(hi)
    for m in _MONEY.finditer(t):
        tail = t[m.end():m.end() + 25].lower()
        if re.match(r"\s*(million|billion|bn\b|[mb]\b|\+? ?(arr|in funding))", tail):
            continue
        vals = []
        for num, suf in ((m.group(1), m.group(2)), (m.group(3), m.group(4))):
            if not num:
                continue
            if (suf or "").lower() == "m":
                vals = []
                break
            v = float(num.replace(",", ""))
            if (suf or "").lower() == "k" or (not suf and m.group(4) and m.group(4).lower() == "k" and v < 1000):
                v *= 1000
            vals.append(v)
        if not vals:
            continue
        if max(vals) < 500 and re.match(r"\s*(/|per |an )\s*(hr|hour)", tail):
            hourly.append(max(vals))
            continue
        annual = [v for v in vals if 50_000 <= v <= 1_500_000]
        if annual:
            lows.append(min(annual))
            highs.append(max(annual))
    return (min(lows) if lows else None, max(highs) if highs else None, max(hourly) if hourly else None)


_WORD_NUM = {w: str(i) for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split(), 1)}
_YEARS = re.compile(r"(?<![\d.$,])(\d{1,2})\s*(\+|plus\b|or more\b)?\s*(?:(?:-|–|—|to)\s*(\d{1,2})\s*(\+)?\s*)?"
                    r"(?:\(\w+\)\s*)?(?:years?|yrs?\b)", re.I)
_NICE_HEADING = re.compile(r"^\W*(preferred|nice[ -]to[ -]have|bonus|plus(es)?\b|additional qualifications)"
                           r"[^.]{0,60}$", re.I)
_OTHER_HEADING = re.compile(r"^\W*(required|requirements|minimum|basic|qualifications|what you|you have|about you|"
                            r"responsibilities|who you are|must[ -]have|compensation|benefits)[^.]{0,60}$", re.I)


def years_required(jd):
    """The experience the posting REQUIRES: the largest required 'N years' floor ('8-10 years' -> 8).
    Ignores 'preferred / nice to have' lines, company history and ages. None if the posting states none."""
    text = re.sub(r"\b(" + "|".join(_WORD_NUM) + r")\b(?=[ \-]*(?:\(\d+\)\s*)?(?:\+\s*)?years?)",
                  lambda m: _WORD_NUM[m.group(1).lower()], jd or "", flags=re.I)
    found, nice_section = [], False
    for line in text.split("\n"):
        if _NICE_HEADING.match(line):
            nice_section = True
        elif _OTHER_HEADING.match(line):
            nice_section = False
        for part in re.split(r"(?<=[.;])\s+", line):
            if nice_section:
                continue
            for m in _YEARS.finditer(part):
                if re.search(r"\b(preferred|nice to have|ideally|a plus|bonus)\b",
                             part[max(0, m.start() - 40):m.end() + 60], re.I):
                    continue  # this figure is optional, not required
                n = int(m.group(1))
                before = part[max(0, m.start() - 45):m.start()].lower()
                after = part[m.end():m.end() + 90].lower()
                if n > 25 or re.match(r"\s*(of age|old\b|ago\b|[- ]?degree)", after) or \
                        re.search(r"(for|over|past|last|nearly|than) (the )?(past |last )?$", before) or \
                        re.search(r"vest|warranty|since", before + after[:20]):
                    continue
                explicit = m.group(2) or m.group(3) or m.group(4) or \
                    re.search(r"at least|minimum( of)?|requires?", before)
                about_work = re.search(r"experience|building|working|work\b|hands[ -]on|industry|professional|"
                                       r"software|engineering|data|machine learning|\bml\b|\bai\b|developing|"
                                       r"leading|designing|shipping|deploying|research|in (a|an) ", after + " " + before)
                if about_work and (explicit or re.match(r"\W*(of )?([\w-]+ ){0,4}experience|\s*(of|in) ", after)):
                    found.append(n)
    return max(found) if found else None


_HARD_BLOCKS = [
    ("citizenship_required", r"(u\.?s\.? citizenship (is )?required|must be (a )?u\.?s\.? citizen|requires? u\.?s\.? "
                             r"citizenship|u\.?s\.? citizens? only|u\.s\. persons? only|citizenship required\s*:?\s*yes|"
                             r"(?m:^)[ \t\-•*]*u\.?s\.? citizen(ship)?[ \t]*\.?[ \t]*(?m:$))"),
    ("clearance_required", r"((active|current|obtain|maintain|hold)[^.\n]{0,40}(security )?clearance|ts/sci|"
                           r"(secret|top secret) clearance|clearance (is )?required|polygraph)"),
    ("phd_required", r"(ph\.?d\.?(?![^.\n]{0,80}(or|/)\s*(equivalent|master|ms\b|m\.s))[^.\n]{0,60}\b(is )?required\b|"
                     r"requires? a ph\.?d(?![^.\n]{0,40}or))"),
    ("membership_required", r"temple recommend"),
    ("contract", r"((?<!no )(?<!not )\bc2c\b|corp[ -]to[ -]corp|w-?2 contract|contract[ -]to[ -]hire|\b\d{1,2}\+?[ -]months? contract|"
                 r"this is a contract (role|position)|(job|employment|position) type\s*:[^\n]{0,30}contract|"
                 r"duration\s*:\s*\d{1,2}\+? ?months?|bill rate)"),
]


def hard_blockers(jd):
    return [name for name, rx in _HARD_BLOCKS if re.search(rx, jd or "", re.I)]


def soft_flags(jd):
    flags = []
    if re.search(r"(5|five) days (a|per|each) week|fully (in[ -]office|on-?site)", jd or "", re.I):
        flags.append("onsite_5_days")
    if re.search(r"(expert\w*|proficien\w+|strong|deep|production)[^.\n]{0,40}\b(rust|golang|cuda)\b", jd or "", re.I):
        flags.append("hard_skill_gap")
    if re.search(r"\b(our client\b(?!s)|my client\b(?!s)|client of ours)|\bon behalf of [^.\n]{0,80}\b(is )?"
                 r"(looking|seeking|hiring)\b", jd or "", re.I):
        flags.append("recruiter_posting")
    elif re.search(r"is (collaborating|partnering) with [^.\n]{0,80}\bto connect (them|you)\b", jd or "", re.I):
        flags.append("recruiter_posting")
    if len(re.findall(r"\bp(?:re|ost)[- ]?sales\b", jd or "", re.I)) >= 2:
        flags.append("presales_duties")
    if re.search(r"english[^.\n]{0,40}\b[bc][12]\+?|\b[bc][12]\+? (level )?(of )?english|upper[- ]intermediate english",
                 jd or "", re.I):
        flags.append("non_us_posting_signs")
    return flags


def remote_unconfirmed(location, jd):
    """A source called it remote, but neither the city-only location nor the posting text does."""
    loc = (location or "").strip()
    return bool(loc) and not (_REMOTE.search(loc) or _VAGUE.match(loc) or BAY.search(loc)
                              or re.search(r"\bremote|work from (home|anywhere)|telecommut", jd or "", re.I))


# job boards / marketplaces that repost other employers' openings under their own name
AGGREGATOR = re.compile(r"jobgether|\bladders\b|talent ?hop|\blensa\b|jobverse|hackajob|remotehunter|jobright|"
                        r"swooped|dataannotation|crossing hurdles|jobs via|job board", re.I)
_OFFICE_AT = re.compile(r"\b(?i:hybrid|on-?site|in[- ](?:the )?office)\b(?: (?:role|position))?(?: based)?"
                        r" (?:in|at|out of) ((?:the )?[A-Z][A-Za-z. ]+(?:, ?[A-Z][A-Za-z ]+)?)")


def office_elsewhere(jd):
    """'Hybrid in New York' style statements that name an office outside the Bay Area (and none inside it)."""
    places = [m.group(1) for m in _OFFICE_AT.finditer(jd or "")]
    return bool(places) and not any(BAY.search(p) for p in places)


_DAYS = r"(?:[2-5]|two|three|four|five)\+?(?: or more)?"
_OFFICE_REQ = re.compile(
    r"in[- ](?:the |an |our )?office[^.\n]{0,40}\b" + _DAYS + r" days (?:a|per|each) week|"
    r"\b" + _DAYS + r" days (?:a|per|each) week[^.\n]{0,50}(?:in[- ](?:the |an |our )?office|on-?site)|"
    r"follows? a hybrid (?:work )?(?:schedule|model)|job designation\W{1,6}hybrid|"
    r"(?:at least|minimum(?: of)?) (?:half|50 ?%)[^.\n]{0,80}in[- ](?:the )?office", re.I)
_REMOTE_CHOICE = re.compile(r"\bor (?:fully[ -])?remote\b(?! flexibility)|fully[ -]remote|100% remote", re.I)


def office_required(jd):
    """The posting itself requires regular office attendance and offers no remote alternative."""
    jd = jd or ""
    if re.search(r"job designation[^a-z]{1,6}hybrid", jd, re.I):  # the role's own designation beats boilerplate
        return True
    return bool(_OFFICE_REQ.search(jd)) and not _REMOTE_CHOICE.search(jd)


STAFFING = re.compile(
    r"jobgether|^dice$|cybercoders|jobot|motion recruitment|teksystems|robert half|insight global|apex systems|kforce|"
    r"randstad|aerotek|actalent|collabera|mastech|mindlance|diverse ?lynx|pyramid consult|compunnel|\bvaco\b|harnham|"
    r"staffing|recruit|\btalent\b|infotech|net2source|judge group|akkodis|experis|xoriant|iconma|toptal|\bturing\b|"
    r"mercor|crossing hurdles|haystack|lensa|ladders|remotehunter|jobright|braintrust|bayone|cynet|dexian|nityo|"
    r"artech|rangam|intelliswift|zealogics|lorven|ampcus|micro1|dataannotation|\boutlier\b|\bclera\b|sd solutions|"
    r"(technologies|solutions|consulting|systems|software|global|info\w*) (llc|inc)\b|it solutions|software solutions|"
    r"consultancy|manpower|\bjudge\b|nvoids|v-?soft|us tech|sunrise systems|princeton it|smartek|tekfortune", re.I)

# ---------------------------------------------------------------- resume fit (keyword coverage)
# canonical term -> pattern. Candidate "has" a term when the pattern occurs in the resume or confirmed skills.
LEXICON = {k: re.compile(v, re.I) for k, v in {
    "python": r"\bpython\b", "sql": r"\bsql\b", "typescript": r"\btypescript\b", "java": r"\bjava\b", "c++": r"c\+\+",
    "rust": r"\brust\b", "go": r"\bgolang\b|\bGo\b(?=[,)/])", "scala": r"\bscala\b", "r": r"\bR\b(?=[,)/])",
    "javascript": r"\bjavascript\b|node\.?js", "react": r"\breact(\.js)?\b",
    "llm": r"\bllms?\b|large language model", "genai": r"gen(erative)? ?ai",
    "agents": r"\bagentic\b|\bagents?\b|multi[ -]agent", "rag": r"\brag\b|retrieval[ -]augmented",
    "vector db": r"vector (database|db|store|search)", "prompting": r"prompt (engineering|design)",
    "fine-tuning": r"fine[ -]?tun", "evaluation": r"\bevals?\b|evaluation (framework|pipeline|harness|metric)|model evaluation|llm evaluation",
    "hallucination": r"hallucinat|guardrail", "mcp": r"\bmcp\b|model context protocol", "langchain": r"lang ?chain",
    "langgraph": r"lang ?graph", "llm apis": r"openai|anthropic|llm apis?|foundation model apis?",
    "rl": r"reinforcement learning|\brlhf\b|\brl\b", "nlp": r"\bnlp\b|natural language", "computer vision": r"computer vision",
    "speech": r"speech (recognition|synthesis)|\basr\b|\btts\b", "recsys": r"recommend(er|ation)|ranking system|learning to rank",
    "forecasting": r"forecast|time[ -]series", "anomaly detection": r"anomaly|fraud detection|outlier detection",
    "classification": r"classification|classifier", "clustering": r"clustering", "causal": r"causal",
    "experimentation": r"a/b test|experimentation|experiment design", "statistics": r"statistic",
    "bayesian": r"bayesian", "optimization": r"operations research|linear programming|mathematical optimi[sz]ation",
    "pytorch": r"pytorch|\btorch\b", "tensorflow": r"tensorflow|keras", "hugging face": r"hugging ?face|transformers",
    "xgboost": r"xgboost|lightgbm|gradient boost", "scikit-learn": r"scikit|sklearn", "jax": r"\bjax\b",
    "ml": r"machine learning|\bml\b", "deep learning": r"deep learning|neural net",
    "mlops": r"ml ?ops|model (deployment|monitoring|serving|lifecycle)", "inference": r"inference|model serving",
    "vllm": r"vllm|tensorrt|triton", "cuda": r"\bcuda\b|gpu kernel", "ray": r"\bray\b(?=[,)/ ])",
    "kubernetes": r"kubernetes|\bk8s\b", "docker": r"docker|containeri[sz]", "terraform": r"terraform",
    "ci/cd": r"ci ?/ ?cd|continuous integration|github actions|jenkins", "git": r"\bgit\b|version control",
    "kubeflow": r"kubeflow", "mlflow": r"mlflow", "airflow": r"airflow", "dbt": r"\bdbt\b",
    "monitoring": r"grafana|prometheus|observability", "aws": r"\baws\b|amazon web services",
    "gcp": r"\bgcp\b|google cloud|vertex ai", "azure": r"\bazure\b", "sagemaker": r"sagemaker", "bedrock": r"bedrock",
    "spark": r"\bspark\b|pyspark", "databricks": r"databricks", "snowflake": r"snowflake", "bigquery": r"big ?query",
    "kafka": r"\bkafka\b", "flink": r"\bflink\b", "hive": r"\bhive\b|hadoop", "data pipelines": r"data pipeline|\betl\b|\belt\b",
    "rest apis": r"rest(ful)? apis?|\bapis?\b", "fastapi": r"fastapi", "distributed systems": r"distributed (system|computing|training)",
    "microservices": r"micro ?services", "salesforce": r"salesforce", "tableau": r"tableau|looker|power ?bi",
    "pinecone": r"pinecone|weaviate|milvus|qdrant", "llamaindex": r"llama ?index", "full stack": r"full[ -]stack|front[ -]?end",
    "leadership": r"mentor|technical lead|cross[ -]functional", "security": r"cyber ?security|threat detection|\bsecurity\b",
    # areas the resume may not cover: listing them keeps the fit score honest
    "c#/.net": r"c#|\.net\b", "angular/vue": r"\bangular\b|\bvue(\.js)?\b", "ruby/php": r"\bruby\b|\bphp\b",
    "mobile": r"\bios\b|\bandroid\b|\bswift\b|kotlin", "databases": r"postgres|mongo ?db|\bredis\b|no ?sql|graphql",
    "bio/chem science": r"bioinformatic|genomic|protein|drug discovery|computational (biology|chemistry)|materials science",
    "robotics": r"robotic|autonomous (driving|vehicle)|\bperception\b|\bslam\b|motion planning",
    "diffusion/vision-language": r"diffusion model|vision[ -]language|multimodal|image generation",
    "graph ml": r"graph neural|\bgnns?\b|knowledge graph", "hpc/storage": r"\bhpc\b|infiniband|nvme|file systems?|\bslurm\b",
    "low-level systems": r"compiler|embedded|firmware|linux kernel|kernel (development|programming)",
    "enterprise platforms": r"servicenow|\bsap\b|power platform|copilot studio|\boracle\b|workday studio",
    "matlab/sas": r"\bmatlab\b|\bsas\b", "healthcare standards": r"\bfhir\b|\bhl7\b|\behr\b|clinical data",
}.items()}
MIN_TERMS = 8
MIN_AI_TERMS = 3  # titles without a core AI/DS phrase need this many AI/ML terms in the posting
_CORE_TITLE = re.compile(r"data scien|machine learning|\bml\b|\bmle\b|applied scien|research scien|deep learning|"
                         r"\bllms?\b|\bnlp\b|ml ?ops|decision scien|\bai (engineer|agent|scientist)|gen ?ai|"
                         r"generative ai|agentic", re.I)
_COUNTRY_CODES = re.compile(r"\b(EUR|SRB|TUR|UKR|MKD|POL|ROU|IND|GBR|DEU|ESP|PRT|BRA|ARG|COL|MEX|BGR|HUN|CZE|PHL)\b")


# Forward Deployed Engineer, AI-focused software/infra engineer and Member of Technical Staff
# roles are in scope. FDE and AI-named engineer titles need one supporting AI term; MTS needs two (ML/AI work only).
_FDE_TITLE = re.compile(r"forward[ -]deployed|\b(ai|ml|llm|genai|gen ai|agent\w*)\b[^,|]{0,30}"
                        r"(solutions? (engineer|architect)|engineer|architect|developer|infra\w*|platform)|"
                        r"(engineer|architect|developer)\b[^|]{0,40}\b(ai|ml|llm|genai|agent\w*)\b", re.I)
_MTS_NON_ML = re.compile(r"hardware|storage|compute|\bsoc\b|\bdft\b|\beda\b|security|gtm|go[ -]to[ -]market|"
                         r"design|silicon|chip|physical|mechanical|sales|product\b", re.I)
_MTS_TITLE = re.compile(r"member of technical staff|\bmts\b", re.I)


def ai_work(title, n_ai):
    """Is this really AI/DS work? A core, FDE or AI-named engineer title needs one supporting term, a Member of
    Technical Staff title two, anything else MIN_AI_TERMS."""
    t = title or ""
    if _CORE_TITLE.search(t) or _FDE_TITLE.search(t):
        return n_ai >= 1
    if _MTS_TITLE.search(t) and not _MTS_NON_ML.search(t):
        return n_ai >= 2
    return n_ai >= MIN_AI_TERMS


def mostly_abroad(location):
    """Aggregator rows listing several non-US country codes next to a US one need a human look."""
    return len(set(_COUNTRY_CODES.findall(location or ""))) >= 2
_AI_TERMS = {"llm", "genai", "agents", "rag", "fine-tuning", "evaluation", "rl", "nlp", "computer vision", "speech",
             "recsys", "forecasting", "anomaly detection", "classification", "pytorch", "tensorflow", "ml",
             "deep learning", "mlops", "inference", "experimentation", "causal", "statistics", "xgboost"}


def terms(text):
    return {k for k, rx in LEXICON.items() if rx.search(text or "")}


def fit(jd, have):
    """(score 0-100, matched, missing, n_ai_terms): share of the JD's lexicon terms that the candidate has."""
    want = terms(jd)
    if not want:
        return 0, [], [], 0
    matched, missing = sorted(want & have), sorted(want - have)
    # a posting naming only a handful of terms cannot prove a 100% fit
    return round(100 * len(matched) / max(len(want), MIN_TERMS)), matched, missing, len(want & _AI_TERMS)
