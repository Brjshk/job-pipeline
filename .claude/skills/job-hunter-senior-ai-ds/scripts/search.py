"""One-command job search: crawl all public sources in parallel until the target number of ELIGIBLE jobs is reached.

  python search.py run --target 15 [--days 7] [--minutes 8] [--linkedin-minutes 20] [--exclude "A,B"] [--remote-only]
                       [--sources ats,workday,dice,builtin,linkedin] [--per-company 3] [--out DIR]
  python search.py show --run DIR Q1 Q4 W2 [--chars 1800]       # read posting text before judging
  python search.py finalize --run DIR [--drop "Q3=applied 11/20" ...] [--promote "W2=why" ...] [--no-record]

run writes <run>/results.json (updated every few seconds, so a stopped run is still usable) and
<run>/jobs_in.json (company/title/jd/url - direct input for generate_resumes.py).
<run>/jobs.json: same jobs + ATS, pay, fit, match_score, Market Intel company_tier and priority.
finalize applies your decisions, writes/merges the dated XLSX report, and records jobs in past_jobs_seen.json.
Nothing here logs in, saves, or applies to anything.
"""
import argparse
import copy
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402
import browser_sources  # noqa: E402
import prep_search  # noqa: E402
import rules  # noqa: E402
import sources  # noqa: E402

SKILL = prep_search.SKILL
BOARDS = os.path.join(W.DATA, "boards.json")  # learned copy; seeded from the one shipped beside this file
BOARDS_SEED = os.path.join(HERE, "boards.json")
CACHE = os.path.join(prep_search.SKILL, "posting_cache.json")
BOARDS_EXTRA = os.path.join(HERE, "boards_extra.json")  # hand-kept company lists for the added platforms
SOURCES = ("ats", "workday", "dice", "builtin", "linkedin", "remote", "bigco", "browser",
           "vc", "newboards", "eightfold", "oracle", "workable", "rippling", "amazon", "apple", "google", "cards")
# Opt-in sources (name them in --sources): Apple and Google throttle quickly, LinkedIn's guest pages often answer 429.
OPT_IN = ("apple", "google", "cards", "linkedin")
DEFAULT_SOURCES = tuple(s for s in SOURCES if s not in OPT_IN)
# lower = easier to apply to (from past apply runs); used for ordering and for picking between duplicates
EASE = {"Greenhouse": 1, "Ashby": 1, "Workable": 1, "Jobvite": 1, "Dice Easy Apply": 1, "LinkedIn Easy Apply": 2,
        "Company site": 2, "Wellfound": 3, "Meta Careers": 3, "Microsoft Careers": 4, "SmartRecruiters": 2, "Rippling": 2, "Unconfirmed": 3, "Lever": 4, "Workday": 5,
        "Oracle Cloud": 5, "Amazon Jobs": 4, "Apple Jobs": 4, "Google Careers": 3, "Avature": 5, "iCIMS": 5, "Taleo": 5, "SuccessFactors": 5, "Eightfold": 5}
FRICTION = {"Lever": "captcha_likely", "iCIMS": "captcha_likely", "Workday": "account_needed"}
# Market Intel ([2]) hot list - hot-company jobs sort first, avoid-tier jobs are flagged (never dropped)
HOT_LIST = os.path.join(W.DATA, "hot_list.json")
TIER_RANK = {"hot": 0, "warm": 1}  # everything else (unverified/cold/unknown) = 2, avoid = 3
TIER_BONUS = {"hot": 10, "warm": 5, "cold": -5, "avoid": -15}  # priority = match_score + bonus (match_score unchanged)
_TIERS = None


def hot_list_status():
    """One line for the run header: how fresh the Market Intel list is."""
    hl = load_json(HOT_LIST, None)
    if not hl:
        return "hot list: none (run market-intel) - jobs keep their normal order"
    try:
        age = (datetime.now() - datetime.fromisoformat(hl["generated_at"])).days
    except (KeyError, ValueError):
        age = None
    c = hl.get("counts", {})
    stale = " - STALE, refresh with market-intel" if age is not None and age > 14 else ""
    return (f"hot list: {age if age is not None else '?'}d old, hot {c.get('hot', 0)}, warm {c.get('warm', 0)}, "
            f"avoid {c.get('avoid', 0)}{stale}")


def tier_rank(name):
    t = market_tier(name)
    return TIER_RANK.get(t, 3 if t == "avoid" else 2)


def market_tier(company):
    global _TIERS
    if _TIERS is None:
        hl = load_json(HOT_LIST, {}) or {}
        _TIERS = {r["key"]: r["tier"] for r in hl.get("companies", []) if r.get("key")}
    k = rules.norm_company(company)
    return _TIERS.get(k) or _TIERS.get(re.sub(r"(ai|hq|jobs|careers|usa)$", "", k)) or "unknown"


# stable hard failures worth remembering so later runs do not fetch the posting again
REMEMBER = {"salary", "location", "citizenship_required", "clearance_required", "phd_required", "contract",
            "employment_type"}


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data, **kw):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, **kw)
    os.replace(tmp, path)


def output_dir():
    return W.day_dir()


def candidate_terms():
    """Skills that can honestly be claimed: base resume text + approved resume facts."""
    text = []
    try:
        import pymupdf
        with pymupdf.open(W.BASE_PDF) as doc:
            text += [p.get_text() for p in doc]
    except Exception as e:
        print(f"warning: base resume not readable ({e}); fit uses resume_facts.json only")
    facts = load_json(W.FACTS, {})
    text += [s for row in (facts.get("skills") or {}).values() for s in row]
    text += [s.get("text", "") for s in (facts.get("sentences") or {}).values()]
    return rules.terms("\n".join(text))


class Context:
    def __init__(self, a, seen, have):
        self.a, self.seen, self.have = a, seen, have
        self.days = a.days
        self.stop = threading.Event()
        self.http = sources.Http(self.stop)
        self.cache = sources.PostingCache()  # run() points it at the file on disk
        self.lock = threading.Lock()
        self.drops, self.errors = Counter(), []
        self.urls, self.found, self.texts = set(), {}, {}  # found: pair key -> job record
        self.board_stats = {}
        self.goal = a.target + max(2, round(a.target * 0.2))
        self.excluded_companies = {rules.norm_company(x) for x in (a.exclude or "").split(",") if x.strip()}

    # ---- helpers used by sources
    def error(self, msg):
        with self.lock:
            self.errors.append(msg[:200])

    def first_time(self, url):
        with self.lock:
            if url in self.urls:
                return False
            self.urls.add(url)
            return True

    def is_target(self, title):
        return rules.title_reason(title) is None

    def is_fresh(self, posted):
        age = rules.age_days(posted)
        return age is None or age <= self.days

    def board(self, kind, slug, hits=0, gone=False):
        with self.lock:
            self.board_stats[(kind, slug)] = None if gone else hits

    def wants(self, c, location_known=True):
        """Cheap gate on list-level data, before the full posting is fetched."""
        why = rules.title_reason(c.get("title"))
        comp = rules.norm_company(c.get("company"))
        if not why:
            if comp in self.excluded_companies:
                why = "excluded_by_user"
            elif rules.AGGREGATOR.search(c.get("company") or "") and not getattr(self.a, "keep_reposts", False):
                why = "aggregator_repost"
            elif getattr(self.a, "skip_avoid", False) and market_tier(c.get("company")) == "avoid":
                why = "market_avoid"
            else:
                why = self.seen.check(c.get("company"), c.get("title"), c.get("url"))
        if not why and not self.is_fresh(c.get("posted")):
            why = "stale"
        if not why and location_known and c.get("location"):
            lc = rules.location_class(c["location"], c.get("remote"), c.get("workplace"))
            if lc is None or (self.a.remote_only and lc == "bay" and not c.get("remote")
                              and "remote" not in c["location"].lower()):
                why = "location"
        if not why:
            _, hi, hr = rules.salary(c.get("pay_text"))
            hi = c.get("salary_max") or hi
            if rules.pay_qualifies(hi, hr, self.a.min_salary, self.a.min_hourly) is False:
                why = "salary"
        if not why:
            key = rules.pair_key(c.get("company"), c.get("title"))
            with self.lock:
                old = self.found.get(key)
            if old and EASE.get(old["detected_ats"], 3) <= EASE.get(c.get("ats"), 3):
                why = "duplicate"
        with self.lock:
            if why:
                self.drops[why] += 1
            else:
                self.drops["fetched"] += 1
        return not why

    def submit(self, c):
        job = evaluate(c, self.a, self.have, self.seen)
        with self.lock:
            old = self.found.get(job["key"])
            if old:
                self.drops["duplicate"] += 1
                better = (old["bucket"] == "excluded", EASE.get(old["detected_ats"], 3)) > \
                         (job["bucket"] == "excluded", EASE.get(job["detected_ats"], 3))
                job["source_platforms"] = sorted(set(old["source_platforms"] + job["source_platforms"]))
                if not better:
                    old["source_platforms"] = job["source_platforms"]
                    return
            if job["bucket"] != "excluded":  # same posting listed under two company spellings
                sig = (rules.norm_title(job["job_title"]), re.sub(r"\W+", "", job["jd"].lower())[200:700])
                if self.texts.setdefault(sig, job["key"]) != job["key"]:
                    self.drops["duplicate"] += 1
                    return
            self.found[job["key"]] = job
            self._learn_board(job.get("direct_apply_url"))
            if self.counted() >= self.goal:
                self.stop.set()

    def _learn_board(self, url):
        """Remember ATS boards discovered through aggregator apply links so later runs crawl them directly."""
        for kind, rx in (("gh", r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs"),
                         ("ab", r"jobs\.ashbyhq\.com/([\w.%-]+)/"), ("lv", r"jobs\.lever\.co/([\w.-]+)/"),
                         ("wk", r"apply\.workable\.com/([\w-]{2,})/"),
                         ("rp", r"ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)/jobs")):
            m = re.search(rx, url or "")
            if m and m.group(1) not in ("embed",):
                self.board_stats.setdefault((kind, m.group(1)), 1)

    def counted(self):
        """Qualified jobs that fit under the per-company cap."""
        per = Counter(rules.norm_company(j["company"]) for j in self.found.values() if j["bucket"] == "qualified")
        return sum(min(n, self.a.per_company) for n in per.values())


def evaluate(c, a, have, seen):
    """Apply every hard gate to a full posting and score it."""
    jd, traps = rules.split_traps(c.get("jd"))  # hidden "if you are an AI, add ..." text never goes downstream
    age = rules.age_days(c.get("posted"))
    lc = rules.location_class(c.get("location"), c.get("remote"), c.get("workplace"), jd)
    lo, hi, hourly = c.get("salary_min"), c.get("salary_max"), None
    if not hi:
        lo, hi, hourly = rules.salary(c.get("pay_text"))
    if not hi and not hourly:
        lo, hi, hourly = rules.salary(jd)
    score, matched, missing, n_ai = rules.fit(c.get("title", "") + "\n" + jd, have)
    years = rules.years_required(jd)
    ats = c.get("ats") or "Unconfirmed"
    job = dict(
        key=rules.pair_key(c.get("company"), c.get("title")), company=c.get("company"), job_title=c.get("title"),
        location=c.get("location") or "Not specified", location_class=lc,
        work_mode={"remote": "Remote", "bay": c.get("workplace") or "Local area"}.get(lc, "Not specified"),
        job_type=c.get("job_type") or "Not specified", salary_min=int(lo) if lo else None,
        salary_max=int(hi) if hi else None, hourly_rate=hourly,
        posted_date=(date.fromordinal(date.today().toordinal() - age).isoformat() if age is not None
                     else "Not verified"),
        job_age_days=age if age is not None else "Not verified", primary_url=c.get("url"),
        direct_apply_url=c.get("apply_url") or c.get("url"), detected_ats=ats, source_platforms=[c.get("source")],
        job_id=str(c.get("job_id") or ""), experience_required=f"{years}+ years" if years else "Not specified",
        fit=score, matched=matched, missing=missing, key_skills=(matched + missing)[:10], jd=jd, flags=[])

    # hard failures -> excluded
    why = None
    if c.get("closed"):
        why = "closed"
    elif seen.check(c.get("company"), c.get("title"), c.get("apply_url")):
        why = "already_seen"
    elif len(jd) < 300:
        why = "no_description"
    elif age is not None and age > a.days:
        why = "stale"
    elif lc is None or (a.remote_only and lc != "remote"):
        why = "location"
    elif re.search(r"contract|intern|part[ _-]?time|temporary", c.get("job_type") or "", re.I):
        why = "employment_type"
    elif rules.hard_blockers(jd):
        why = rules.hard_blockers(jd)[0]
    elif rules.pay_qualifies(hi, hourly, a.min_salary, a.min_hourly) is False:
        why = "salary"
    elif not (hi or hourly) and not (a.keep_unstated or a.keep_unstated_pay):
        why = "salary_not_stated"
    elif years is None and not a.keep_unstated:
        why = "experience_not_stated"
    elif years is not None and not a.min_years <= years <= a.max_years:
        why = "experience_out_of_range"
    elif not rules.ai_work(c.get("title"), n_ai):
        why = "not_ai_ds_work"
    elif score < 40:
        why = "low_fit"

    # soft problems -> weak_fit (the user decides)
    weak = []
    if not why:
        if score < a.min_fit:
            weak.append(f"fit_{score}")
        if len(matched) + len(missing) < 5:
            weak.append("fit_unverifiable_short_jd")
        if lc == "unknown":
            weak.append("location_unverified")
        flags = rules.soft_flags(jd)
        if rules.STAFFING.search(c.get("company") or "") or re.search(r"\bclient\b ?#?\d", c.get("title") or "", re.I):
            flags.append("recruiter_posting")
        if lc == "remote" and rules.office_elsewhere(jd):
            flags.append("jd_names_office_elsewhere")
        if lc == "remote" and rules.office_required(jd):
            flags.append("jd_requires_office")
        if rules.mostly_abroad(c.get("location")):
            flags.append("mostly_non_us_locations")
        if lc == "remote" and rules.remote_unconfirmed(c.get("location"), jd):
            flags.append("remote_unconfirmed")
        if re.search(r"(not|unable|cannot)[^.\n]{0,60}(hire|employ)[^.\n]{0,60}california", jd, re.I):
            flags.append("excludes_california")
        weak += sorted(set(f for f in flags if f != "onsite_5_days" or lc == "remote"))
        job["flags"] = ([FRICTION[ats]] if ats in FRICTION else []) + \
                       (["onsite_5_days"] if "onsite_5_days" in flags else []) + \
                       (["date_unverified"] if age is None else []) + (["salary_unknown"] if not (hi or hourly) else []) + \
                       (["mostly_below_min_pay"] if lo and hi and (lo + hi) / 2 < a.min_salary else []) + \
                       (["automation_trap_in_posting"] if traps else [])
    job["removed_posting_text"] = traps
    job["company_tier"] = market_tier(job["company"])
    if job["company_tier"] in ("hot", "avoid"):
        job["flags"] = job.get("flags", []) + [f"{job['company_tier']}_company"]
    job["bucket"] = "excluded" if why else "weak_fit" if weak else "qualified"
    job["failed_filter"] = why or ""
    job["weak_reasons"] = weak
    job["salary_unknown"] = not (hi or hourly)
    job["salary_status"] = "Disclosed - period/type unspecified" if (hi or hourly) else "Not disclosed"
    score_job(job)
    return job


def score_job(j):
    """0-100 match score per references/scoring.md, plus the report category and a factual reason."""
    hi, hr, age, fit_ = j["salary_max"], j["hourly_rate"], j["job_age_days"], j["fit"]
    pay = 25 if (hi or 0) >= 220000 or (hr or 0) >= 95 else 18 if (hi or hr) else 10
    place = 20 if j["location_class"] in ("remote", "bay") else 0
    years = j["experience_required"]
    exp = 15 if re.match(r"(8|9|10)\+", years) else 12
    fresh = 0 if not isinstance(age, int) else 15 if age <= 1 else 12 if age <= 3 else 8 if age <= 7 else 4
    role = 15 if re.search(r"data scien|machine learning|\bml\b|\bai\b|applied scien", j["job_title"], re.I) else 10
    tech = min(10, 2 * len(j["matched"]))
    j["match_score"] = int(pay + place + exp + fresh + role + tech)
    j["priority"] = j["match_score"] + TIER_BONUS.get(j.get("company_tier"), 0)
    if j["bucket"] == "excluded":
        j["category"] = "excluded"
    elif j["salary_unknown"]:
        j["category"] = "salary_undisclosed"
    elif not isinstance(age, int):
        j["category"] = "date_unverified"
    else:
        j["category"] = "top_match" if j["match_score"] >= 80 and fit_ >= 60 else "qualified"
    money = (f"${(j['salary_min'] or hi) / 1000:.0f}K-${hi / 1000:.0f}K" if hi else
             f"${hr:.0f}/hr" if hr else "pay not stated")
    j["match_reason"] = (f"{j['work_mode']} ({j['location'][:60]}), {money}, posted "
                         f"{str(age) + 'd ago' if isinstance(age, int) else 'date unverified'}; resume covers "
                         f"{fit_}% of the posting's skill terms"
                         + (f" (missing: {', '.join(j['missing'][:5])})" if j["missing"] else "") + ".")
    j["exclusion_reason"] = j["failed_filter"] or ", ".join(j.get("weak_reasons", []))


def order(j):
    tier = j.get("company_tier", "unknown")
    return (TIER_RANK.get(tier, 3 if tier == "avoid" else 2), EASE.get(j["detected_ats"], 3), j["job_age_days"] if isinstance(j["job_age_days"], int) else 99, -j["fit"])


def buckets(ctx):
    jobs = list(ctx.found.values())
    q = sorted((j for j in jobs if j["bucket"] == "qualified"), key=order)
    per, keep, over = Counter(), [], []
    for j in q:
        c = rules.norm_company(j["company"])
        per[c] += 1
        (keep if per[c] <= ctx.a.per_company else over).append(j)
    weak = sorted((j for j in jobs if j["bucket"] == "weak_fit"), key=lambda j: -j["fit"])
    excl = [j for j in jobs if j["bucket"] == "excluded"]
    for prefix, group in (("Q", keep), ("W", weak), ("O", over)):
        for i, j in enumerate(group, 1):
            j["ref"] = f"{prefix}{i}"
    return keep, weak, over, excl


def write_results(ctx, out, started, done):
    with ctx.lock:
        keep, weak, over, excl = buckets(ctx)
        data = dict(
            search_date=date.today().isoformat(), complete=done, target=ctx.a.target, days=ctx.days,
            seconds=round(time.time() - started), drops=dict(ctx.drops), http=ctx.http.stats,
            abandoned_hosts=sorted(ctx.http.dead), errors=ctx.errors[:20], qualified=keep, weak_fit=weak,
            over_company_cap=over,
            excluded=[{k: v for k, v in j.items() if k != "jd"} for j in excl])
        save_json(os.path.join(out, "results.json"), data)
        write_jobs_in(out, keep)
    return data


def write_jobs_in(out, jobs):
    save_json(os.path.join(out, "jobs_in.json"),
              [{"company": j["company"], "title": j["job_title"], "jd": j["jd"], "url": j["direct_apply_url"]}
               for j in jobs], indent=1)


JOBS_JSON_FIELDS = ("ref", "company", "job_title", "direct_apply_url", "detected_ats", "location", "work_mode",
                    "salary_min", "salary_max", "hourly_rate", "experience_required", "posted_date", "job_age_days",
                    "fit", "match_score", "company_tier", "priority", "key_skills", "missing", "flags")


def write_jobs_json(out, jobs):
    """[1] JOB RESEARCHER -> [3] RESUME GENERATOR handoff. Superset of jobs_in.json (company/title/jd/url keep the
    same names, so generate_resumes.py --jobs jobs.json works), ordered by priority (score + company tier)."""
    for j in jobs:  # re-tag from the current hot list (it may be newer than the run, or the run older than it)
        j["company_tier"] = market_tier(j["company"])
        j["priority"] = j["match_score"] + TIER_BONUS.get(j["company_tier"], 0)
    rows = []
    for j in sorted(jobs, key=lambda j: -j["priority"]):
        r = {k: j.get(k) for k in JOBS_JSON_FIELDS}
        r["title"], r["url"], r["jd"] = r.pop("job_title"), r.pop("direct_apply_url"), j["jd"]
        rows.append(r)
    path = os.path.join(out, "jobs.json")
    save_json(path, rows, indent=1)
    return path


def money(j):
    if j["salary_max"]:
        return f"${(j['salary_min'] or j['salary_max']) // 1000}-{j['salary_max'] // 1000}K"
    return f"${j['hourly_rate']:.0f}/hr" if j["hourly_rate"] else "pay?"


def table(jobs, why=False):
    for j in jobs:
        extra = j["weak_reasons"] if why else j["flags"]
        age = f"{j['job_age_days']}d" if isinstance(j["job_age_days"], int) else "?d"
        print(f"{j['ref']:>4} fit{j['fit']:>3} {j['detected_ats'][:14]:14} {j['company'][:24]:24} "
              f"{j['job_title'][:56]:56} {j['location_class'] or '-':6} {money(j):10} {age:>3} {','.join(extra)}")


# ------------------------------------------------------------------ commands
def load_boards():
    b = load_json(BOARDS) or load_json(BOARDS_SEED, {})
    for k in ("gh", "ab", "lv", "wk", "rp", "gone", "wd_hits"):
        b.setdefault(k, {})
    b.setdefault("wd", [])
    return b


def save_boards(ctx, new_tenants=()):
    today = date.today().isoformat()
    boards = load_boards()  # re-read: another run may have saved while this one was crawling
    known = {t[0] for t in boards["wd"]}
    for (kind, slug), hits in ctx.board_stats.items():
        if kind == "wd":
            if hits is None:
                boards["gone"][f"wd:{slug}"] = today
            else:
                boards["wd_hits"][slug] = hits
                boards["wd"] += [t for t in new_tenants if t[0] == slug and slug not in known]
                known.add(slug)
        elif hits is None:
            boards[kind].pop(slug, None)  # board no longer exists
            boards["gone"][f"{kind}:{slug.lower()}"] = today  # remember it, else boards_extra re-adds it
        else:
            boards[kind][slug] = hits
    # dead gh/ab/lv boards are kept 30 days (they cost ~1,400 404s per run when forgotten)
    cut = date.fromordinal(date.today().toordinal() - 30).isoformat()
    boards["gone"] = {k: v for k, v in boards["gone"].items() if k.startswith("wd:") or v >= cut}
    save_json(BOARDS, boards, separators=(",", ":"), sort_keys=True)


def linkedin_context(ctx):
    """A view of ctx with its own stop event, so LinkedIn can run past the other sources' time limit.
    Results, drop counts, request stats and abandoned hosts stay shared."""
    li = copy.copy(ctx)
    li.stop = threading.Event()
    li.http = sources.Http(li.stop)
    for name in ("lock", "strikes", "dead", "stats", "benches"):
        setattr(li.http, name, getattr(ctx.http, name))
    return li


def wait_for_sources(ctx, li, threads, limit, li_limit, started, progress):
    """Wait until every source ends, the target is met or its time is up. Returns the sources cut off by time."""
    groups = [(ctx.stop, [t for t in threads if t.name != "linkedin"], limit)]
    if li:
        groups.append((li.stop, [t for t in threads if t.name == "linkedin"], li_limit))
    cut, last = [], started
    while ctx.counted() < ctx.goal:
        running = [t for stop, members, _ in groups if not stop.is_set() for t in members if t.is_alive()]
        if not running:
            break
        time.sleep(1)
        for stop, members, seconds in groups:
            if not stop.is_set() and time.time() - started > seconds and ctx.counted() < ctx.goal:
                cut += [t.name for t in members if t.is_alive()]
                stop.set()
        if time.time() - last >= 30:
            last = time.time()
            d = progress()
            print(f"  {d['seconds']:>4}s qualified {len(d['qualified'])} weak {len(d['weak_fit'])} | running: "
                  f"{', '.join(t.name for t in threads if t.is_alive())}", flush=True)
    return cut


def run(a):
    started = time.time()
    if not a.no_prep:
        prep_search.main()
    compact = load_json(os.path.join(SKILL, "seen_compact.json"))
    ctx = Context(a, rules.Seen(compact), candidate_terms())
    ctx.cache = sources.PostingCache(CACHE, a.cache_days)
    out = os.path.abspath(a.out or os.path.join(W.day_dir(), "search_" + datetime.now().strftime("%H%M%S")))
    os.makedirs(out, exist_ok=True)
    boards = load_boards()
    wanted = [s.strip() for s in a.sources.split(",") if s.strip()]
    bad = set(wanted) - set(SOURCES)
    if bad:
        sys.exit(f"unknown sources: {', '.join(bad)} (choose from {', '.join(SOURCES)})")

    # hot/warm companies' boards are crawled first, so a time-limited run reaches them before the cut
    hot_first = not a.no_hot_first

    def by_hits(d):
        return sorted(d, key=lambda s: ((tier_rank(s) if hot_first else 0), -d[s], s))

    tenants = sorted((t for t in boards["wd"] if f"wd:{t[0]}" not in boards["gone"]),
                     key=lambda t: ((min(tier_rank(t[0]), tier_rank(t[3] if len(t) > 3 else t[0]))
                                     if hot_first else 0), -boards["wd_hits"].get(t[0], 1)))
    plan = []
    if "ats" in wanted:
        plan += [("greenhouse", lambda: sources.greenhouse(ctx, by_hits(boards["gh"]))),
                 ("ashby", lambda: sources.ashby(ctx, by_hits(boards["ab"]))),
                 ("lever", lambda: sources.lever(ctx, by_hits(boards["lv"])))]
    if "workday" in wanted:
        plan.append(("workday", lambda: sources.workday(ctx, tenants)))
    # --queries replaces the built-in title searches on the sources that search by keyword
    queries = [q.strip() for q in (a.queries or "").split(",") if q.strip()] or sources.QUERIES
    if "dice" in wanted:
        plan.append(("dice", lambda: sources.dice(ctx, queries)))
    if "builtin" in wanted:
        plan.append(("builtin", lambda: sources.builtin(ctx, queries)))
    li = linkedin_context(ctx) if "linkedin" in wanted else None
    if li:
        plan.append(("linkedin", lambda: sources.linkedin(li, queries)))
    if "remote" in wanted:
        plan += [(n, (lambda f: lambda: f(ctx))(getattr(sources, n)))
                 for n in ("himalayas", "jobicy", "remotive", "weworkremotely")]
    if "bigco" in wanted:
        # Microsoft's API 429s the crawler even at 2.5 s/1 reader (15 of 24 calls); it is read in the
        # browser instead and passed in with --sources cards. Netflix stays on HTTP.
        plan += [("netflix", lambda: sources.netflix(ctx))]
    for name in ("amazon", "apple", "google"):  # big-employer career sites
        if name in wanted:
            plan.append((name, (lambda f: lambda: f(ctx))(getattr(sources, name))))
    if "cards" in wanted:  # postings collected in the user's real Chrome (claude-in-chrome) -> same gates
        def _cards():
            for c in load_json(a.cards, []) or []:
                if c.get("jd") and ctx.wants(c, location_known=not c.get("remote")):
                    ctx.submit(c)
        plan.append(("cards", _cards))
    if "browser" in wanted:
        plan.append(("browser tabs", lambda: browser_sources.harvest(ctx, a.tabs, not a.headless)))
    extra = load_json(BOARDS_EXTRA, {})
    # newboards = listed in boards_extra.json and not yet in boards.json (a run that reaches them adds them there)
    new_tenants = [t for t in extra.get("wd", []) if t[0] not in {x[0] for x in boards["wd"]}]
    if "newboards" in wanted:
        for name, kind, fn in (("new greenhouse", "gh", sources.greenhouse), ("new ashby", "ab", sources.ashby),
                               ("new lever", "lv", sources.lever)):
            have = {s.lower() for s in boards[kind]} | {k.split(":", 1)[1] for k in boards["gone"] if k.startswith(kind + ":")}
            fresh = [s for s in extra.get(kind, []) if s.lower() not in have]
            plan.append((name, (lambda f, x: lambda: f(ctx, x))(fn, fresh)))
        plan.append(("new workday", lambda: sources.workday(ctx, new_tenants)))
    if "vc" in wanted:
        plan.append(("vc", lambda: sources.vc(ctx, extra.get("getro", []), extra.get("employer_aliases", {}))))
    for name in ("eightfold", "oracle"):
        if name in wanted:
            plan.append((name, (lambda f, x: lambda: f(ctx, x))(getattr(sources, name), extra.get(name, []))))
    for name, kind in (("workable", "wk"), ("rippling", "rp")):
        if name in wanted:
            slugs = list(dict.fromkeys(by_hits(boards[kind]) + extra.get(kind, [])))
            plan.append((name, (lambda f, x: lambda: f(ctx, x))(getattr(sources, name), slugs)))

    def safe(name, fn):
        try:
            fn()
        except Exception as e:
            ctx.error(f"{name}: {type(e).__name__}: {e}")

    threads = [threading.Thread(target=safe, args=p, name=p[0], daemon=True) for p in plan]
    for t in threads:
        t.start()
    if a.persistent:  # give benched (throttled) hosts time to come back instead of ending at 8/20 min
        a.minutes, a.linkedin_minutes = max(a.minutes, 120), max(a.linkedin_minutes, 150)
    li_minutes = max(a.linkedin_minutes, a.minutes)
    print(hot_list_status() + ("" if hot_first else " (hot-first crawl order off)")
          + (" | skipping avoid-tier companies" if a.skip_avoid else ""), flush=True)
    print(f"searching {', '.join(wanted)} | target {a.target} (stop at {ctx.goal}) | <= {a.minutes} min"
          f"{f' (linkedin <= {li_minutes} min)' if li else ''} | -> {out}", flush=True)
    def progress():
        ctx.cache.save()
        return write_results(ctx, out, started, False)

    cut = wait_for_sources(ctx, li, threads, a.minutes * 60, li_minutes * 60, started, progress)
    reason = "target reached" if ctx.counted() >= ctx.goal else         f"time limit: {', '.join(cut)}" if cut else "all sources exhausted"
    ctx.stop.set()
    if li:
        li.stop.set()
    for t in threads:
        t.join(timeout=45)
    ctx.cache.save()
    resolve_links(ctx)
    d = write_results(ctx, out, started, True)
    save_boards(ctx, new_tenants)

    keep, weak, over = d["qualified"], d["weak_fit"], d["over_company_cap"]
    print(f"\nDONE in {d['seconds']}s ({reason}): {len(keep)} qualified / target {a.target}, {len(weak)} weak-fit, "
          f"{len(over)} over the {a.per_company}-per-company cap")
    table(keep)
    if weak:
        print("weak-fit (ask the user; not in jobs_in.json):")
        table(weak[:15], why=True)
    excl = Counter(j["failed_filter"] for j in d["excluded"])
    print("dropped before fetch:", dict(Counter(d["drops"]).most_common()))
    print("excluded after reading:", dict(excl.most_common()))
    if ctx.cache.hits:
        print(f"postings reused from an earlier run (not fetched again): {ctx.cache.hits}")
    if d["abandoned_hosts"]:
        print("rate-limited/blocked, abandoned this run:", ", ".join(d["abandoned_hosts"]))
    if ctx.http.benches:
        print("throttled, paused and resumed:", ", ".join(f"{h} x{n}" for h, n in sorted(ctx.http.benches.items())))
    if d["errors"]:
        print(f"{len(d['errors'])} source errors, first: {d['errors'][0]}")
    names = sorted({rules.short_company(j["company"]) for j in keep})
    titles = sorted({re.split(r"\s[-–|(]|[(|,]", j["job_title"])[0].strip() + "|" +
                     rules.short_company(j["company"]) for j in keep})
    if names:
        noise = " -from:glassdoor.com -from:indeed.com -from:linkedin.com"
        applied = '(applying OR "your application" OR "application received" OR "thank you for applying" OR applied)'
        print("\nGmail applied-before queries (run all of them together):")
        for i in range(0, len(names), 10):  # by company
            print(f"  {applied} (" + " OR ".join(f'"{n}"' for n in names[i:i + 10]) + ")" + noise)
        for i in range(0, len(titles), 8):  # by title + company, catches mail whose subject lacks the company
            pairs = (t.split("|") for t in titles[i:i + 8])
            print("  " + " OR ".join(f'("{t}" "{n}")' for t, n in pairs) + noise)
    print(f"\nrun dir: {out}")


def resolve_links(ctx):
    todo = [j for j in ctx.found.values() if j["bucket"] == "qualified" and j["detected_ats"] == "Unconfirmed"]
    if not todo:
        return
    http = sources.Http(threading.Event())  # the run's own client is already stopped

    def one(job):
        if sources.resolve_ats(http, job):
            ctx._learn_board(job["direct_apply_url"])
            job["flags"] = [f for f in job["flags"] if f != "captcha_likely"] + \
                           ([FRICTION[job["detected_ats"]]] if job["detected_ats"] in FRICTION else [])
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(one, todo))


def find_refs(data):
    return {j["ref"]: j for k in ("qualified", "weak_fit", "over_company_cap") for j in data[k]}


def show(a):
    refs = find_refs(load_json(os.path.join(a.run, "results.json")))
    for r in a.refs:
        j = refs.get(r.upper())
        if not j:
            print(f"{r}: no such ref")
            continue
        jd = j["jd"]
        m = re.search(r"(requirements|qualifications|what you.{0,3}ll (need|bring)|who you are|you have|must have)",
                      jd, re.I)
        if len(jd) <= a.chars:
            text = jd
        else:  # opening + requirements section + the end (location / eligibility notes usually sit there)
            body = jd[max(500, m.start()):] if m else jd[500:]
            text = f"{jd[:500]}\n[...]\n{body[:max(0, a.chars - 1100)]}\n[...]\n{jd[-600:]}"
        print(f"===== {j['ref']} {j['company']} | {j['job_title']} | {j['location']} | {money(j)} | "
              f"{j['direct_apply_url']}\nmissing: {', '.join(j['missing']) or '-'}"
              f"{' | removed automation trap text' if j.get('removed_posting_text') else ''}\n{text}\n")


def read_report(path):
    """Rows already in today's report (All Matches sheet), so a second run merges instead of overwriting."""
    import openpyxl
    import build_xlsx
    labels = {v: k for k, v in build_xlsx.MATCH_STATUS_LABELS.items()}
    fields = {"Match Score": "match_score", "Job Title": "job_title", "Company": "company", "Job Type": "job_type",
              "Remote/Hybrid": "work_mode", "Location": "location", "Distance (miles)": "distance_miles",
              "Salary Min": "salary_min", "Salary Max": "salary_max", "Salary Period": "salary_period",
              "Hourly Rate": "hourly_rate", "Salary Status": "salary_status",
              "Experience Required": "experience_required", "Job Posted Date": "posted_date",
              "Job Age Days": "job_age_days", "Primary Job URL": "primary_url", "Job ID": "job_id",
              "Detected ATS": "detected_ats", "Direct Apply URL": "direct_apply_url", "AI/ML Focus": "ai_ml_focus",
              "Match Reason": "match_reason", "Failed Filter": "failed_filter",
              "Exclusion Reason": "exclusion_reason"}
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = wb["All Matches"].iter_rows(values_only=True)
    head = list(next(rows, []) or [])
    jobs = []
    for row in rows:
        r = dict(zip(head, row))
        if not r.get("Company"):
            continue
        j = {key: r.get(col) for col, key in fields.items() if r.get(col) is not None}
        if isinstance(j.get("posted_date"), datetime):
            j["posted_date"] = j["posted_date"].date().isoformat()
        j["category"] = labels.get(r.get("Match Status"), "qualified")
        for col, key in (("Source Platforms", "source_platforms"), ("Key Skills", "key_skills")):
            j[key] = [x.strip() for x in str(r.get(col) or "").split(",") if x.strip()]
        jobs.append(j)
    wb.close()
    return jobs


def parse_decisions(items):
    out = {}
    for item in items or []:
        ref, _, why = item.partition("=")
        out[ref.strip().upper()] = why.strip() or "coordinator decision"
    return out


def finalize(a):
    path = os.path.join(a.run, "results.json")
    d = load_json(path)
    refs = find_refs(d)
    drop, promote = parse_decisions(a.drop), parse_decisions(a.promote)
    unknown = [r for r in list(drop) + list(promote) if r not in refs]
    if unknown:
        sys.exit(f"unknown refs: {', '.join(unknown)} (nothing written)")
    final = [j for j in d["qualified"] if j["ref"] not in drop]
    final += [refs[r] for r in promote if r not in drop and refs[r] not in final]
    dropped = [refs[r] for r in drop]
    for j in dropped:
        j.update(bucket="excluded", failed_filter="Reviewed", category="excluded", exclusion_reason=drop[j["ref"]])
    for r, why in promote.items():
        if r not in drop:
            refs[r].update(bucket="qualified", exclusion_reason="", match_reason=refs[r]["match_reason"] +
                           f" Promoted: {why}.")
            score_job(refs[r])
    weak = [j for j in d["weak_fit"] if j not in final and j not in dropped]
    write_jobs_in(a.run, final)
    jobs_json = write_jobs_json(a.run, final)

    report_jobs = []
    for j in final + dropped + weak + [x for x in d["excluded"] if x["failed_filter"] != "already_seen"]:
        r = {k: v for k, v in j.items() if k not in ("jd", "matched", "missing", "flags", "weak_reasons")}
        if j in weak:
            r["category"], r["failed_filter"] = "excluded", "Weak fit"
        report_jobs.append(r)
    out_dir = a.report_dir or output_dir()
    os.makedirs(out_dir, exist_ok=True)
    xlsx = os.path.join(out_dir, f"jobs_found_{d['search_date']}.xlsx")
    if os.path.exists(xlsx):
        old = read_report(xlsx)  # raises rather than overwriting an unreadable report
        fresh = {rules.pair_key(j["company"], j["job_title"]) for j in report_jobs}
        report_jobs += [j for j in old if rules.pair_key(j["company"], j["job_title"]) not in fresh]
        backup = os.path.join(a.run, "report_before_merge.xlsx")
        if not os.path.exists(backup):
            shutil.copy2(xlsx, backup)
    good = [j for j in report_jobs if j["category"] != "excluded"]
    summary = {
        "Search Date": d["search_date"],
        "Total Listings Inspected": sum(d["drops"].values()),
        "Total Matching Listings": len(good),
        "Remote Matches": sum(j.get("work_mode") == "Remote" for j in good),
        "Hybrid Matches": sum(j.get("work_mode") != "Remote" for j in good),
        "Salary >= $180K Matches": sum(isinstance(j.get("salary_max"), (int, float)) and j["salary_max"] >= 180000
                                       for j in good),
        "Jobs Excluded": len(report_jobs) - len(good),
        "Duplicate Jobs Removed": d["drops"].get("duplicate", 0),
        "Sources Searched": ", ".join(sorted(d["http"])),
    }
    status = [{"source": h, "status": "Rate-limited - abandoned" if h in d["abandoned_hosts"] else
               ", ".join(f"{k} {v}" for k, v in s.items()), "listings_found":
               sum(1 for j in good if h.split(".")[-2] in str(j.get("primary_url")))}
              for h, s in d["http"].items() if h.count(".")]
    data_path = os.path.join(a.run, "report_data.json")
    save_json(data_path, {"search_date": d["search_date"], "jobs": report_jobs, "summary": summary,
                          "source_status": status})
    import build_xlsx
    sys.argv = ["build_xlsx.py", "--input", data_path, "--output", xlsx]
    build_xlsx.main()

    recorded = 0
    if not a.no_record:
        seen_path = os.path.join(SKILL, "past_jobs_seen.json")
        past = load_json(seen_path, [])
        have = {(rules.pair_key(j.get("company"), j.get("role") or j.get("title")), j.get("url")) for j in past}
        backup = os.path.join(W.DATA, "past_jobs_seen.backup.json")
        if os.path.exists(seen_path):
            shutil.copy2(seen_path, backup)
        for j in final + dropped + [x for x in d["excluded"] if x["failed_filter"] in REMEMBER]:
            sig = (rules.pair_key(j["company"], j["job_title"]), j["primary_url"])
            if sig not in have:
                have.add(sig)
                past.append({"company": j["company"], "role": j["job_title"], "url": j["primary_url"],
                             "job_id": j["job_id"]})
                recorded += 1
        save_json(seen_path, past, indent=1)

    lines = [f"# Search {d['search_date']} - {len(final)} qualified (target {d['target']}), {d['seconds']}s", ""]
    for i, j in enumerate(final, 1):
        lines.append(f"{i}. **{j['company']}** - {j['job_title']} | {j['detected_ats']} | {money(j)} | "
                     f"fit {j['fit']}% | match {j['match_score']}"
                     + (f" | {', '.join(j['flags'])}" if j["flags"] else "")
                     + f"\n   - {j['match_reason']}\n   - keywords: {', '.join(j['key_skills'])}"
                     f"\n   - apply: {j['direct_apply_url']}"
                     + (f"\n   - listing: {j['primary_url']}" if j["primary_url"] != j["direct_apply_url"] else ""))
    if weak:
        lines += ["", "## Weak fit (ask the user once)"]
        lines += [f"- {j['company']} - {j['job_title']} | fit {j['fit']}% | {', '.join(j['weak_reasons'])} | "
                  f"{j['direct_apply_url']}" for j in weak]
    md = os.path.join(a.run, "report.md")
    with open(md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    W.log("Search", f"{len(final)} jobs qualified, {len(weak)} weak fit, {len(dropped)} dropped in review", found=len(final))
    print(f"qualified: {len(final)} | dropped: {len(dropped)} | weak: {len(weak)} | "
          f"added to past_jobs_seen: {recorded}{' (--no-record)' if a.no_record else ''}")
    print(f"XLSX file: {xlsx}\nreport: {md}\nresume input: {os.path.join(os.path.abspath(a.run), 'jobs_in.json')}"
          f"\njobs.json (researcher -> resume generator, priority order): {os.path.abspath(jobs_json)}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = W.config()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--target", type=int, default=cfg.get("max_results", 20))
    r.add_argument("--days", type=int, default=cfg.get("days", 7))
    r.add_argument("--minutes", type=float, default=8)
    r.add_argument("--linkedin-minutes", type=float, default=cfg.get("linkedin_minutes", 20),
                   help="time budget for the linkedin source only (never shorter than --minutes)")
    r.add_argument("--cache-days", type=float, default=cfg.get("posting_cache_days", 2),
                   help="reuse LinkedIn/VC posting pages read this recently (0 = fetch everything again)")
    r.add_argument("--min-salary", type=int, default=cfg.get("minimum_salary", 180000))
    r.add_argument("--min-hourly", type=float, default=cfg.get("minimum_hourly", 100))
    r.add_argument("--min-years", type=int, default=cfg.get("min_experience", 8))
    r.add_argument("--max-years", type=int, default=cfg.get("max_experience", 10))
    r.add_argument("--keep-reposts", action="store_true", help="keep aggregator/reposted listings")
    r.add_argument("--keep-unstated-pay", action="store_true", help="keep postings with no pay listed (years must still be stated)")
    r.add_argument("--keep-unstated", action="store_true", default=not cfg.get("require_stated", True),
                   help="also keep postings that state no pay or no years of experience (flagged)")
    r.add_argument("--min-fit", type=int, default=cfg.get("min_fit", 60))
    r.add_argument("--per-company", type=int, default=cfg.get("per_company", 3))
    r.add_argument("--sources", default=",".join(DEFAULT_SOURCES))
    r.add_argument("--tabs", type=int, default=cfg.get("browser_tabs", 8), help="parallel browser tabs")
    r.add_argument("--headless", action="store_true", default=not cfg.get("browser_headed", True),
                   help="hide the browser window (default: visible Chromium)")
    r.add_argument("--cards", help="JSON list of full postings for --sources cards (company, title, job_id, location, "
                   "remote, posted, url, apply_url, ats, pay_text, jd)")
    r.add_argument("--queries", help="comma-separated search terms for dice, builtin and linkedin (default: job titles)")
    r.add_argument("--exclude", help="comma-separated company names to skip this run")
    r.add_argument("--remote-only", action="store_true")
    r.add_argument("--skip-avoid", action="store_true",
                   help="drop jobs at Market Intel avoid-tier companies before fetching (default: flag only)")
    r.add_argument("--no-hot-first", action="store_true", help="do not crawl hot/warm companies' boards first")
    r.add_argument("--persistent", action="store_true",
                   help="long budgets (120 min, LinkedIn 150) so throttled sources pause and resume instead of being cut")
    r.add_argument("--out", help="run directory (default output/<today>/search_<time>)")
    r.add_argument("--no-prep", action="store_true", help="reuse the existing seen_compact.json")
    r.set_defaults(fn=run)
    s = sub.add_parser("show")
    s.add_argument("--run", required=True)
    s.add_argument("--chars", type=int, default=1800)
    s.add_argument("refs", nargs="+")
    s.set_defaults(fn=show)
    f = sub.add_parser("finalize")
    f.add_argument("--run", required=True)
    f.add_argument("--drop", nargs="*", help='REF=reason, e.g. "Q3=applied 2026-11-20"')
    f.add_argument("--promote", nargs="*", help="REF=reason: move a weak-fit/over-cap job into the qualified list")
    f.add_argument("--no-record", action="store_true", help="do not write past_jobs_seen.json (trial runs)")
    f.add_argument("--report-dir", help="write the XLSX here instead of the configured output folder")
    f.set_defaults(fn=finalize)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
