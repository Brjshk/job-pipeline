"""Public job-source crawlers for search.py. Plain HTTP only: no logins, cookies or private API keys.

Each source(ctx, ...) lists postings, asks ctx.wants(card) (cheap title/dedupe/date/location gate) and only then
fetches the full posting and hands it to ctx.submit(card). ctx.stop is set once the target or time budget is hit.
A host that keeps answering 403/429 is benched: every request to it pauses (5, 10, 20, 30 min...) and then resumes at a
slower pace (2026-12-03 user request: come back to throttled sources instead of dropping them). Only after
MAX_BENCHES pauses, or a Retry-After longer than an hour, is it abandoned for the run. Being benched IS honouring
the rate limit: no proxies, header rotation, cookies or challenge solving (never work around blocks).
"""
import base64
import gzip
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

from rules import W, norm_title, salary, strip_html

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
      "Accept-Language": "en-US", "Accept-Encoding": "gzip"}
GONE = object()  # 404/410: board or posting does not exist
MAX_RETRY_AFTER = 3600  # a site asking for a longer pause than this is left alone for the rest of the run
BENCH_SECONDS = (300, 600, 1200, 1800)  # pause lengths for a throttling host (the last one repeats)
MAX_BENCHES = 6  # pauses before a host is abandoned for the run


def retry_after(headers):
    """Seconds a Retry-After header asks for (number or HTTP date); None if absent or unreadable."""
    value = str((headers or {}).get("Retry-After") or "").strip()
    if value.isdigit():
        return int(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time()) if value else None
    except (TypeError, ValueError):
        return None


class Http:
    def __init__(self, stop, spacing=None, breaker=6):
        self.stop, self.breaker = stop, breaker
        # slowed LinkedIn/Workday/Microsoft and added Netflix after 429s (13/20/13/5) in that day's run
        self.spacing = spacing or {"www.linkedin.com": 3.0, "builtin.com": 0.35, "www.dice.com": 0.25, "workday": 0.2,
                                   "himalayas.app": 0.3, "jobicy.com": 0.5, "remotive.com": 2.0,
                                   "apply.careers.microsoft.com": 2.5, "explore.jobs.netflix.net": 3.0,  # 2026-12-08: 46%/18% 429 at 1.2/1.5 s
                                   "api.ashbyhq.com": 0.15,  # Ashby API tripped the breaker in the ATS-board run
                                   "www.amazon.jobs": 0.5, "jobs.apple.com": 1.0, "www.google.com": 2.0}  # 2026-12-04
        self.lock = threading.Lock()
        self.next_at, self.strikes, self.dead, self.stats = {}, {}, set(), {}
        self.cool = {}  # slot -> time until which a Retry-After header asked us to pause
        self.recent = {}  # host key -> last WINDOW outcomes (True = refused/throttled), for the rolling breaker
        self.benches = {}  # host key -> pauses taken so far this run

    def _wait_turn(self, slot):
        """Wait for this host's pace and any pause it asked for. False if the run is stopping."""
        while True:
            now = time.time()
            gap = self.spacing.get(slot, 0)
            if not gap and self.cool.get(slot, 0) <= now:
                return True
            with self.lock:
                gap = self.spacing.get(slot, 0)
                at = max(self.next_at.get(slot, 0), self.cool.get(slot, 0), now)
                self.next_at[slot] = at + gap
            if self.stop.wait(max(0, at - now)):
                return False
            if self.cool.get(slot, 0) <= time.time() + 0.01:  # else a 429 arrived while waiting: queue again
                return True

    def _pause(self, slot, seconds):
        """The host said how long to stay away: every reader of it waits, not just the one that was refused."""
        with self.lock:
            self.cool[slot] = max(self.cool.get(slot, 0), time.time() + seconds)

    WINDOW, WINDOW_MIN, WINDOW_SHARE = 20, 12, 0.4  # abandon a host that refuses >= 40% of its last 20 requests

    def _bench(self, key, slot, seconds=None):
        """Throttled: every reader of this host pauses, then resumes at half the pace. Abandoned after MAX_BENCHES."""
        with self.lock:
            n = self.benches.get(key, 0) + 1
            self.benches[key] = n
            if n > MAX_BENCHES:
                self.dead.add(key)
                return
            secs = seconds or BENCH_SECONDS[min(n, len(BENCH_SECONDS)) - 1]
            until = time.time() + secs
            tenant = key.endswith("myworkdayjobs.com")
            for k in ({key} if tenant else {key, slot}):
                self.cool[k] = max(self.cool.get(k, 0), until)
            self.recent[key], self.strikes[key] = [], 0
            if not tenant:
                self.spacing[slot] = min(15.0, max(self.spacing.get(slot, 0), 0.5) * 2)
            self.stats.setdefault(key, {}).setdefault("benched", 0)
            self.stats[key]["benched"] += 1
        print(f"  [{key}] throttled: pausing {round(secs / 60)} min (pause {n}/{MAX_BENCHES}), then resuming slower",
              flush=True)

    def _note(self, key, refused, slot=None):
        """Rolling breaker: a success no longer hides a host that keeps throttling us (LinkedIn 2026-12-02: 52x 429
        and 50 dropped connections among 143 OK answers never reached the consecutive-strike limit)."""
        bench = False
        with self.lock:
            w = self.recent.setdefault(key, [])
            w.append(bool(refused))
            del w[:-self.WINDOW]
            bench = len(w) >= self.WINDOW_MIN and sum(w) / len(w) >= self.WINDOW_SHARE
        if bench:
            self._bench(key, slot or key)

    def _count(self, host, key):
        if host.endswith("myworkdayjobs.com"):
            with self.lock:
                self.stats.setdefault("workday", {}).setdefault(key, 0)
                self.stats["workday"][key] += 1
            if key in ("ok", "gone"):
                return  # per-tenant lines only for problems, so results.json stays small
            host = "workday:" + host.split(".")[0]
        with self.lock:
            self.stats.setdefault(host, {}).setdefault(key, 0)
            self.stats[host][key] += 1

    def get(self, url, data=None, headers=None, tries=3, timeout=20):
        """Response text, GONE for 404/410, or None (failed / host abandoned / run stopping)."""
        host = urllib.parse.urlsplit(url).netloc
        wd = host.endswith("myworkdayjobs.com")
        # Workday tenants share one PACE ("workday" slot) but are throttled/benched/abandoned PER TENANT
        # (key = host). Before, one tenant's 429/403 benched every Workday site for 5-30 min (7 times in 4 days).
        key = host
        for attempt in range(tries):
            if self.stop.is_set() or key in self.dead:
                return None
            if wd and self.cool.get(key, 0) > time.time():
                return None  # this tenant is paused: skip it, don't hold a reader for minutes
            slot = "workday" if wd else (host if host in self.spacing else key)
            if not self._wait_turn(slot):
                return None
            if key in self.dead:  # abandoned while this request was queued
                return None
            try:
                req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                self._count(key, "ok")
                self._note(key, False, slot)
                with self.lock:
                    self.strikes[key] = 0
                return raw.decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    self._count(key, "gone")
                    return GONE
                self._count(key, f"http{e.code}")
                if wd and e.code == 403:
                    with self.lock:
                        self.strikes[key] = self.strikes.get(key, 0) + 1
                        if self.strikes[key] >= 2:
                            self.dead.add(key)  # tenant forbids the public endpoint - skip it this run
                    return None
                if e.code in (403, 429):
                    self._note(key, True, slot)
                    with self.lock:
                        self.strikes[key] = self.strikes.get(key, 0) + 1
                        strike_out = self.strikes[key] >= self.breaker
                    asked = retry_after(e.headers)
                    if asked is not None and asked > MAX_RETRY_AFTER:
                        self.dead.add(key)
                        return None
                    if strike_out or (asked is not None and asked > 120):
                        self._bench(key, slot, asked if asked and asked > 120 else None)
                    elif asked is not None:
                        self._pause(key if wd else slot, asked)  # a Workday tenant pauses alone
                    elif wd:  # no Retry-After from one tenant -> that tenant cools 60 s; shared pace untouched
                        self._pause(key, 60)
                        return None  # (live test: 13x429 from 4 tenants had pushed the shared pace 0.2 s -> 12 s)
                    elif slot in self.spacing:  # no Retry-After: back off our own pace (x1.5, max 12 s) for the rest of the run
                        with self.lock:
                            self.spacing[slot] = min(12.0, self.spacing[slot] * 1.5)
                    if self.stop.wait(3 * (attempt + 1)):
                        return None
                elif e.code < 500:
                    return None
                else:
                    self.stop.wait(1 + attempt)
            except Exception as e:
                self._count(key, f"neterr_{type(e).__name__}")
                if isinstance(e, (urllib.error.URLError, ConnectionError)) and not isinstance(e, TimeoutError):
                    self._note(key, True, slot)  # dropped/reset connections are how some hosts throttle
                self.stop.wait(1)
        return None

    def json(self, url, **kw):
        t = self.get(url, **kw)
        if t is None or t is GONE:
            return t
        try:
            return json.loads(t)
        except ValueError:
            return None


class PostingCache:
    """Posting pages already read, kept for a few days so a later run spends its time on postings not yet read.
    Only the page content is kept: every run applies its own gates and dedupe to it again."""

    def __init__(self, path=None, days=0):
        self.path, self.ttl = path, days * 86400
        self.lock = threading.Lock()
        self.hits = 0
        self.data = self._read()

    def _read(self):
        if not self.path or self.ttl <= 0:
            return {}
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            cutoff = time.time() - self.ttl
            return {k: v for k, v in saved.items() if v[0] >= cutoff}
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError):
            return {}  # missing or damaged cache: read the pages again

    def get(self, key):
        with self.lock:
            v = self.data.get(key)
            if v:
                self.hits += 1
        return dict(v[1]) if v else None

    def put(self, key, value):
        with self.lock:
            self.data[key] = [time.time(), value]

    def save(self):
        if not self.path or self.ttl <= 0:
            return
        with self.lock:
            merged = {**self._read(), **self.data}  # another run may have saved meanwhile
            tmp = f"{self.path}.{os.getpid()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(merged, f)
                os.replace(tmp, self.path)
            except OSError:
                pass  # the cache only saves time; never fail a search over it


def fan_out(ctx, fn, items, workers):
    def run(item):
        if not ctx.stop.is_set():
            try:
                fn(item)
            except Exception as e:  # one bad board must never kill a source
                ctx.error(f"{fn.__name__}: {type(e).__name__}: {e}")
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(run, items))


ATS_HOSTS = [("greenhouse.io", "Greenhouse"), ("gh_jid=", "Greenhouse"), ("ashbyhq.com", "Ashby"),
             ("lever.co", "Lever"), ("myworkdayjobs.com", "Workday"), ("myworkdaysite.com", "Workday"),
             ("icims.com", "iCIMS"), ("oraclecloud.com", "Oracle Cloud"), ("smartrecruiters.com", "SmartRecruiters"),
             ("successfactors", "SuccessFactors"), ("jobvite.com", "Jobvite"), ("workable.com", "Workable"),
             ("avature.net", "Avature"), ("taleo.net", "Taleo"), ("rippling.com", "Rippling"),
             ("eightfold.ai", "Eightfold")]


def ats_of(url, default="Unconfirmed"):
    u = (url or "").lower()
    return next((name for frag, name in ATS_HOSTS if frag in u), default)


def pretty(slug):
    return re.sub(r"[-_.]+", " ", slug).strip().title()


# ------------------------------------------------------------------ ATS board APIs
def greenhouse(ctx, slugs):
    base = "https://boards-api.greenhouse.io/v1/boards/"

    def board(slug):
        d = ctx.http.json(f"{base}{slug}/jobs")  # light list: ~50x smaller than ?content=true
        if d is GONE:
            return ctx.board("gh", slug, gone=True)
        if not d:
            return
        hits = 0
        for j in d.get("jobs", []):
            card = dict(source="Greenhouse", ats="Greenhouse", company=j.get("company_name") or pretty(slug),
                        title=j.get("title"), location=(j.get("location") or {}).get("name", ""),
                        posted=(j.get("first_published") or j.get("updated_at") or "")[:10],
                        url=j.get("absolute_url"))
            hits += ctx.is_target(card["title"])
            if not ctx.wants(card):
                continue
            x = ctx.http.json(f"{base}{slug}/jobs/{j['id']}?pay_transparency=true")
            if not isinstance(x, dict):
                continue
            pay = [p for p in x.get("pay_input_ranges") or [] if p.get("currency_type", "USD") == "USD"]
            if pay:
                card["salary_min"] = min(p.get("min_cents") or 0 for p in pay) / 100 or None
                card["salary_max"] = max(p.get("max_cents") or 0 for p in pay) / 100 or None
            card.update(jd=strip_html(x.get("content")), apply_url=card["url"],
                        job_id=f"{j['id']}")
            ctx.submit(card)
        ctx.board("gh", slug, hits=hits)

    fan_out(ctx, board, slugs, 12)


def ashby(ctx, slugs):
    def board(slug):
        d = ctx.http.json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(slug)}"
                          "?includeCompensation=true")
        if d is GONE:
            return ctx.board("ab", slug, gone=True)
        if not d:
            return
        hits = 0
        for j in d.get("jobs", []):
            if j.get("isListed") is False:
                continue
            locs = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
            country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or "")
            card = dict(source="Ashby", ats="Ashby", company=pretty(slug), title=j.get("title"),
                        location=" | ".join(filter(None, locs + [country])), remote=bool(j.get("isRemote")),
                        workplace=j.get("workplaceType") or "", posted=(j.get("publishedAt") or "")[:10],
                        url=j.get("jobUrl"), job_type=j.get("employmentType") or "")
            hits += ctx.is_target(card["title"])
            if not ctx.wants(card):
                continue
            card.update(jd=j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")),
                        apply_url=j.get("applyUrl") or card["url"], job_id=j.get("id"),
                        pay_text=(j.get("compensation") or {}).get("compensationTierSummary") or "")
            ctx.submit(card)
        ctx.board("ab", slug, hits=hits)

    fan_out(ctx, board, slugs, 8)


def lever(ctx, slugs):
    def board(slug):
        d = ctx.http.json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(slug)}?mode=json")
        if d is GONE:
            return ctx.board("lv", slug, gone=True)
        if not isinstance(d, list):
            return
        hits = 0
        for j in d:
            cat = j.get("categories") or {}
            locs = cat.get("allLocations") or [cat.get("location", "")]
            card = dict(source="Lever", ats="Lever", company=pretty(slug), title=j.get("text"),
                        location=" | ".join(filter(None, locs + [j.get("country") or ""])),
                        workplace=j.get("workplaceType") or "", posted=j.get("createdAt"), url=j.get("hostedUrl"),
                        job_type=cat.get("commitment") or "")
            hits += ctx.is_target(card["title"])
            if not ctx.wants(card):
                continue
            parts = [j.get("descriptionPlain") or ""]
            parts += [f"{x.get('text', '')}\n{strip_html(x.get('content'))}" for x in j.get("lists") or []]
            parts.append(j.get("additionalPlain") or "")
            sr = j.get("salaryRange") or {}
            if sr.get("max") and "year" in str(sr.get("interval", "year")):
                card["salary_min"], card["salary_max"] = sr.get("min"), sr.get("max")
            card.update(jd="\n".join(parts), apply_url=j.get("applyUrl") or card["url"], job_id=j.get("id"))
            ctx.submit(card)
        ctx.board("lv", slug, hits=hits)

    fan_out(ctx, board, slugs, 8)


# ------------------------------------------------------------------ Workday (public CxS endpoint)
WD_QUERIES = (("machine learning", 3), ("data scientist", 2), ("AI engineer", 3))


def workday(ctx, tenants):
    head = {"Content-Type": "application/json", "Accept": "application/json"}

    def tenant(t):
        ten, wd, site, name = t
        host = f"https://{ten}.wd{wd}.myworkdayjobs.com"
        base = f"{host}/wday/cxs/{ten}/{site}"
        seen, hits = {}, 0
        for q, pages in WD_QUERIES:
            for page in range(pages):
                body = {"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": q}
                d = ctx.http.json(base + "/jobs", data=json.dumps(body).encode(), headers=head, tries=2)
                if d is GONE:
                    return ctx.board("wd", ten, gone=True)
                if not d:
                    break
                rows = [p for p in d.get("jobPostings", []) if p.get("externalPath")]
                fresh_page = 0
                for p in rows:
                    path = p["externalPath"]
                    card = dict(source="Workday", ats="Workday", company=name, title=p.get("title"),
                                location=p.get("locationsText") or "", posted=p.get("postedOn") or "",
                                url=f"{host}/en-US/{site}{path}")
                    fresh_page += ctx.is_fresh(card["posted"])
                    if path in seen:
                        continue
                    seen[path] = 1
                    hits += ctx.is_target(card["title"])
                    if not ctx.wants(card, location_known=not re.match(r"\d+ Locations", card["location"])):
                        continue
                    x = ctx.http.json(base + path, headers={"Accept": "application/json"}, tries=2)
                    info = (x or {}).get("jobPostingInfo") if isinstance(x, dict) else None
                    if not info:
                        continue
                    country = (info.get("country") or {}).get("descriptor") or ""
                    locs = [info.get("location") or ""] + (info.get("additionalLocations") or [])
                    card.update(location=" | ".join(filter(None, locs + [country])),
                                workplace=info.get("remoteType") or "", job_type=info.get("timeType") or "",
                                url=info.get("externalUrl") or card["url"], jd=strip_html(info.get("jobDescription")),
                                job_id=info.get("jobReqId") or path.rsplit("_", 1)[-1],
                                closed=info.get("canApply") is False)
                    card["apply_url"] = card["url"]
                    ctx.submit(card)
                if len(rows) < 20 or not fresh_page:
                    break
        ctx.board("wd", ten, hits=hits)

    fan_out(ctx, tenant, tenants, 8)


# ------------------------------------------------------------------ Dice (public search + posting pages)
QUERIES = ["senior data scientist", "staff machine learning engineer", "senior AI engineer", "staff data scientist",
           "senior machine learning engineer", "principal data scientist", "staff AI engineer",
           "principal machine learning engineer", "lead data scientist", "senior applied scientist",
           "generative AI engineer", "forward deployed AI engineer", "agentic AI", "LLM engineer", "MLOps engineer",
           "AI platform engineer", "principal AI engineer", "lead machine learning engineer", "AI architect",
           "NLP engineer", "decision scientist", "recommendation systems engineer"]


def ld_posting(page):
    for m in re.finditer(r"<script[^>]*ld(?:\+|&#x2B;)json[^>]*>(.*?)</script>", page, re.S):
        d = None
        for raw in (m.group(1), m.group(1).replace("&#x2B;", "+")):
            try:
                d = json.loads(raw)
                break
            except ValueError:
                continue
        items = d.get("@graph", [d]) if isinstance(d, dict) else (d or [])
        for x in items:
            if isinstance(x, dict) and x.get("@type") == "JobPosting":
                return x
    return {}


def _ld_pay(x, card):
    base = x.get("baseSalary") or {}
    v = base.get("value") if isinstance(base, dict) else None
    if isinstance(v, dict) and str(v.get("unitText", "YEAR")).upper().startswith("YEAR"):
        card.setdefault("salary_min", v.get("minValue"))
        if v.get("maxValue"):
            card["salary_max"] = float(v["maxValue"])


def dice(ctx, queries=QUERIES):
    areas = ("&filters.workplaceTypes=Remote",
             "&location=San%20Jose%2C%20CA%2C%20USA&latitude=37.3382&longitude=-121.8863&countryCode2=US"
             "&radius=50&radiusUnit=mi")
    window = "ONE" if ctx.days <= 1 else "THREE" if ctx.days <= 3 else "SEVEN"

    def search(task):
        q, area = task
        for page in (1, 2, 3):
            h = ctx.http.get(f"https://www.dice.com/jobs?q={urllib.parse.quote(q)}&filters.postedDate={window}"
                             f"&filters.employmentType=FULLTIME{area}&page={page}")
            if not isinstance(h, str):
                return
            chunks = h.split('data-job-guid="')[1:]
            new = 0
            for b in chunks:
                guid = b[:36]
                title = re.search(r'data-testid="job-search-job-detail-link"[^>]*aria-label="([^"]+)"', b)
                comp = re.search(r'data-testid="job-card-company-name" title="([^"]+)"', b)
                where = re.search(r"<p[^>]*>([^<]*)<!-- --> *\S+ *<!-- -->([^<]*)</p>", b)
                pay = re.search(r'id="salary-label"[^>]*>([^<]*)<', b)
                if not (title and comp):
                    continue
                url = "https://www.dice.com/job-detail/" + guid
                card = dict(source="Dice", ats="Dice", company=strip_html(comp.group(1)),
                            title=strip_html(title.group(1)), location=where.group(1) if where else "",
                            remote="Remote" in area, url=url, pay_text=pay.group(1) if pay else "")
                new += ctx.first_time(url)
                if not ctx.wants(card):
                    continue
                p = ctx.http.get(url)
                if not isinstance(p, str):
                    continue
                x = ld_posting(p)
                flat = p.replace('\\"', '"')
                apply = re.search(r'"applicationDetail":\{"type":"APPLY_TO_URL","url":"([^"]+)"', flat)
                apply = apply.group(1).replace("\\u0026", "&") if apply else ""
                card.update(jd=strip_html(x.get("description")), posted=(x.get("datePosted") or "")[:10],
                            job_type=str(x.get("employmentType") or ""),
                            remote=x.get("jobLocationType") == "TELECOMMUTE", job_id=guid,
                            apply_url=apply or url, ats=ats_of(apply, "Company site") if apply else "Dice Easy Apply")
                _ld_pay(x, card)
                ctx.submit(card)
            if len(chunks) < 10 or not new:
                return

    fan_out(ctx, search, [(q, a) for q in queries for a in areas], 4)


# ------------------------------------------------------------------ Built In
def builtin(ctx, queries=QUERIES):
    bases = ("https://builtin.com/jobs/remote?search={q}&daysSinceUpdated={d}&country=USA&allLocations=true&page={p}",
             "https://builtin.com/jobs?search={q}&daysSinceUpdated={d}&city=San+Jose&state=California&country=USA&page={p}",
             "https://builtin.com/jobs?search={q}&daysSinceUpdated={d}&city=San+Francisco&state=California&country=USA&page={p}")
    window = 1 if ctx.days <= 1 else 3 if ctx.days <= 3 else 7

    def search(task):
        q, base = task
        for page in (1, 2, 3):
            h = ctx.http.get(base.format(q=urllib.parse.quote_plus(q), d=window, p=page))
            if not isinstance(h, str):
                return
            new = 0
            for b in h.split('data-id="job-card"')[1:]:
                m = re.search(r'href="(/job/[^"]+/(\d+))"[^>]*data-id="job-card-title"[^>]*>(.*?)</a>', b, re.S)
                comp = re.search(r'data-id="company-title"[^>]*>(.*?)</a>', b, re.S)
                if not (m and comp):
                    continue
                url = "https://builtin.com" + m.group(1)
                card = dict(source="Built In", ats="Unconfirmed", company=strip_html(comp.group(1)),
                            title=strip_html(m.group(3)), location="", url=url, remote="/remote" in base)
                new += ctx.first_time(url)
                if not ctx.wants(card, location_known=False):
                    continue
                p = ctx.http.get(url)
                if not isinstance(p, str):
                    continue
                x = ld_posting(p)
                places = x.get("jobLocation") or []
                places = places if isinstance(places, list) else [places]
                where = []
                for pl in places:
                    a = pl.get("address") or {}
                    where.append(", ".join(filter(None, (a.get("addressLocality"), a.get("addressRegion"),
                                                         a.get("addressCountry")))))
                allowed = json.dumps(x.get("applicantLocationRequirements") or "")
                remote = x.get("jobLocationType") == "TELECOMMUTE" and (not allowed.strip('"') or "USA" in allowed
                                                                          or "United States" in allowed)
                apply = re.search(r'"(?:howToApply|applyUrl)"\s*:\s*"([^"]+)"', p)
                apply = apply.group(1).replace("\\u0026", "&").replace("\\/", "/") if apply else ""
                if not apply.startswith("http") or "builtin.com" in apply:
                    apply = ""  # Built In's redirect needs a login; resolve_ats() looks for the company board instead
                card.update(jd=strip_html(x.get("description")), posted=(x.get("datePosted") or "")[:10],
                            job_type=str(x.get("employmentType") or ""), remote=remote,
                            location=" | ".join(where), apply_url=apply or url, ats=ats_of(apply), job_id=m.group(2),
                            closed="Sorry, this job was removed" in p)
                _ld_pay(x, card)
                ctx.submit(card)
            if not new:
                return

    fan_out(ctx, search, [(q, b) for q in queries for b in bases], 3)


# ------------------------------------------------------------------ LinkedIn guest pages (rate limited: go slow)
def linkedin(ctx, queries=QUERIES):
    api = "https://www.linkedin.com/jobs-guest/jobs/api"
    window = f"r{max(1, ctx.days) * 86400}"
    missed_pages, missed_postings = [], []

    def posting(card):
        """Read one posting (or reuse it) and submit it. False if the page could not be fetched."""
        key = "li:" + card["job_id"]
        got = ctx.cache.get(key)
        if got is None:
            p = ctx.http.get(f"{api}/jobPosting/{card['job_id']}")
            if p is GONE:
                return True
            if not isinstance(p, str):
                return False
            jd = re.search(r"show-more-less-html__markup[^>]*>(.*?)</div>", p, re.S)
            apply = re.search(r'id="applyUrl"[^>]*><!--"(.*?)"-->', p)
            apply = apply.group(1).replace("&amp;", "&") if apply else ""
            if apply:
                q_ = urllib.parse.parse_qs(urllib.parse.urlsplit(apply).query)
                apply = q_.get("url", [apply])[0]
            pay = re.search(r"compensation__salary[^>]*>\s*(.*?)\s*</div>", p, re.S)
            got = dict(jd=strip_html(jd.group(1)) if jd else "", apply=apply, easy="apply-link-onsite" in p,
                       pay=strip_html(pay.group(1)) if pay else "", closed="No longer accepting applications" in p)
            if got["jd"]:  # an empty page may be a temporary interstitial: read it again next time
                ctx.cache.put(key, got)
        card.update(jd=got["jd"], apply_url=got["apply"] or card["url"],
                    ats="LinkedIn Easy Apply" if got["easy"] else ats_of(got["apply"]),
                    pay_text=got["pay"] or card["pay_text"], closed=got["closed"])
        ctx.submit(card)
        return True

    def search(task):
        q, (loc, remote), first = task
        for page in range(first, 3):
            h = ctx.http.get(f"{api}/seeMoreJobPostings/search?keywords={urllib.parse.quote(q)}"
                             f"&location={urllib.parse.quote(loc)}&f_TPR={window}&f_JT=F&f_SB2=8"
                             f"{'&f_WT=2' if remote else ''}&start={page * 10}")
            if not isinstance(h, str):
                if h is None:
                    missed_pages.append((q, (loc, remote), page))
                return
            blocks = h.split("<li")[1:]
            for b in blocks:
                m = re.search(r"jobPosting:(\d+)", b)
                if not m:
                    continue

                def f(rx):
                    x = re.search(rx, b, re.S)
                    return strip_html(x.group(1)) if x else ""
                jid = m.group(1)
                card = dict(source="LinkedIn", ats="Unconfirmed", company=f(r'base-search-card__subtitle">(.*?)</h4>'),
                            title=f(r'base-search-card__title">(.*?)</h3>'), job_id=jid,
                            location=f(r'job-search-card__location">(.*?)</span>'), remote=remote,
                            posted=f(r'datetime="([\d-]+)"'), url="https://www.linkedin.com/jobs/view/" + jid,
                            pay_text=f(r'job-search-card__salary-info">(.*?)</span>'))
                if ctx.wants(card, location_known=not remote) and not posting(card):
                    missed_postings.append(card)
            if len(blocks) < 10:
                return

    near = (W.config().get("local_area") or {}).get("linkedin_name", "San Francisco Bay Area")
    areas = (("United States", True),) + (((near, False),) if near else ())
    fan_out(ctx, search, [(q, a, 0) for q in queries for a in areas], 2)
    # one more try, at the same polite pace, for whatever failed (nothing happens if the host was abandoned)
    again, missed_pages = list(missed_pages), []
    fan_out(ctx, search, again, 1)
    again, missed_postings = list(missed_postings), []

    def retry(card):
        if not posting(card):
            missed_postings.append(card)

    fan_out(ctx, retry, again, 1)
    if missed_pages or missed_postings:
        with ctx.lock:
            ctx.drops["linkedin_pages_unread"] += len(missed_pages)
            ctx.drops["linkedin_postings_unread"] += len(missed_postings)


# ------------------------------------------------------------------ remote-job boards (public JSON / RSS feeds)
REMOTE_QUERIES = ["machine learning", "data science", "data scientist", "AI engineer", "applied scientist",
                  "generative AI", "LLM"]
_US_OK = re.compile(r"\b(usa?|united states|anywhere|worldwide|north america)\b", re.I)


def _day(value):
    """ISO date from epoch seconds, ISO text or an RSS date."""
    if isinstance(value, (int, float)) or str(value).isdigit():
        return time.strftime("%Y-%m-%d", time.gmtime(int(value)))
    v = str(value or "")
    if re.match(r"\d{4}-\d\d-\d\d", v):
        return v[:10]
    try:
        return parsedate_to_datetime(v).date().isoformat()
    except (TypeError, ValueError):
        return ""


def _feed_card(ctx, source, company, title, url, where, posted, jd, job_type="", lo=None, hi=None, pay_text=""):
    """Shared path for feeds that return the whole posting in the list."""
    if not (company and title and url) or (where and not _US_OK.search(where)):
        return
    card = dict(source=source, ats="Unconfirmed", company=company, title=title, url=url, remote=True,
                location=("Remote - " + where)[:200] if where else "Remote", posted=posted, pay_text=pay_text)
    if hi:
        card["salary_min"], card["salary_max"] = lo, hi
    if not ctx.first_time(url) or not ctx.wants(card):
        return
    card.update(jd=strip_html(jd), apply_url=url, job_type=job_type, job_id="")
    ctx.submit(card)


def himalayas(ctx):
    def search(q):
        for page in range(1, 6):
            d = ctx.http.json("https://himalayas.app/jobs/api/search?q=" + urllib.parse.quote(q) +
                              f"&country=US&sort=recent&page={page}")
            if not isinstance(d, dict) or not d.get("jobs"):
                return
            fresh = 0
            for j in d["jobs"]:
                posted = _day(j.get("pubDate"))
                fresh += ctx.is_fresh(posted)
                places = j.get("locationRestrictions") or []
                places = [p if isinstance(p, str) else p.get("name", "") for p in places]
                if places and not any(_US_OK.search(p) for p in places):
                    continue
                yearly = str(j.get("salaryPeriod", "")).lower() in ("annual", "yearly", "year") \
                    and (j.get("currency") or "USD") == "USD"
                _feed_card(ctx, "Himalayas", j.get("companyName"), j.get("title"),
                           j.get("applicationLink") or j.get("guid"),
                           "United States" if places else "", posted, j.get("description"), j.get("employmentType", ""),
                           j.get("minSalary") if yearly else None, j.get("maxSalary") if yearly else None)
            if not fresh:
                return

    fan_out(ctx, search, REMOTE_QUERIES, 3)


def jobicy(ctx):
    def search(tag):
        d = ctx.http.json("https://jobicy.com/api/v2/remote-jobs?count=50&geo=usa&tag=" + urllib.parse.quote(tag))
        for j in (d or {}).get("jobs", []) if isinstance(d, dict) else []:
            yearly = str(j.get("salaryPeriod", "")).startswith("year") and j.get("salaryCurrency", "USD") == "USD"
            _feed_card(ctx, "Jobicy", strip_html(j.get("companyName")), strip_html(j.get("jobTitle")), j.get("url"),
                       j.get("jobGeo", ""), _day(j.get("pubDate")), j.get("jobDescription"),
                       " ".join(j.get("jobType") or []), _num(j.get("salaryMin")) if yearly else None,
                       _num(j.get("salaryMax")) if yearly else None)

    fan_out(ctx, search, REMOTE_QUERIES, 2)


def _num(v):
    try:
        return float(v) or None
    except (TypeError, ValueError):
        return None


def remotive(ctx):
    # their terms ask for few requests: one per query
    def search(q):
        d = ctx.http.json("https://remotive.com/api/remote-jobs?search=" + urllib.parse.quote(q))
        for j in (d or {}).get("jobs", []) if isinstance(d, dict) else []:
            _feed_card(ctx, "Remotive", j.get("company_name"), j.get("title"), j.get("url"),
                       j.get("candidate_required_location", ""), _day(j.get("publication_date")), j.get("description"),
                       j.get("job_type", ""), pay_text=j.get("salary") or "")

    fan_out(ctx, search, ["machine learning", "data scientist", "AI engineer"], 1)


def weworkremotely(ctx):
    def feed(cat):
        x = ctx.http.get(f"https://weworkremotely.com/categories/{cat}.rss")
        if not isinstance(x, str):
            return
        for item in x.split("<item>")[1:]:
            def tag(name):
                m = re.search(rf"<{name}>(.*?)</{name}>", item, re.S)
                return re.sub(r"^<!\[CDATA\[|\]\]>$", "", m.group(1)).strip() if m else ""
            company, _, title = strip_html(tag("title")).partition(": ")
            where = strip_html(tag("region"))
            _feed_card(ctx, "We Work Remotely", company, title, tag("link"), where, _day(tag("pubDate")),
                       tag("description"), strip_html(tag("type")))

    fan_out(ctx, feed, ["remote-programming-jobs", "remote-back-end-programming-jobs",
                        "remote-full-stack-programming-jobs", "remote-devops-sysadmin-jobs"], 2)


# ------------------------------------------------------------------ large employers with their own career APIs
BIGCO_QUERIES = ["machine learning", "data scientist", "applied scientist", "AI engineer", "generative AI"]


def microsoft(ctx):
    api = "https://apply.careers.microsoft.com/api/pcsx/"

    def search(q):
        for start in range(0, 60, 10):
            # the site's own Senior filter cuts list pages and detail calls (browser test: 0x 429)
            d = ctx.http.json(f"{api}search?domain=microsoft.com&query={urllib.parse.quote(q)}"
                              f"&location=United%20States&start={start}&sort_by=timestamp&filter_seniority=Senior")
            rows = ((d or {}).get("data") or {}).get("positions") if isinstance(d, dict) else None
            if not rows:
                return
            fresh = 0
            for p in rows:
                posted = _day(p.get("postedTs"))
                fresh += ctx.is_fresh(posted)
                url = f"https://apply.careers.microsoft.com/careers/job/{p.get('id')}"
                card = dict(source="Microsoft Careers", ats="Microsoft Careers", company="Microsoft",
                            title=p.get("name"), url=url, posted=posted,
                            location=" | ".join(p.get("standardizedLocations") or p.get("locations") or []),
                            workplace=p.get("workLocationOption") or "")
                if not ctx.first_time(url) or not ctx.wants(card, location_known=False):
                    continue
                x = ctx.http.json(f"{api}position_details?position_id={p.get('id')}&domain=microsoft.com&hl=en")
                info = (x or {}).get("data") if isinstance(x, dict) else None
                if not info:
                    continue
                kind = info.get("efcustomTextEmploymentType")
                card.update(location=" | ".join(info.get("locations") or [card["location"]]),
                            jd=strip_html(info.get("jobDescription")), apply_url=url,
                            job_type=" ".join(kind) if isinstance(kind, list) else str(kind or ""),
                            job_id=str(info.get("displayJobId") or ""))
                ctx.submit(card)
            if not fresh:
                return

    fan_out(ctx, search, BIGCO_QUERIES, 1)  # one reader (3 parallel readers tripped 429)


def netflix(ctx):
    api = "https://explore.jobs.netflix.net/api/apply/v2/jobs"

    def search(q):
        for start in range(0, 40, 10):
            d = ctx.http.json(f"{api}?domain=netflix.com&query={urllib.parse.quote(q)}&start={start}&num=10&sort_by=new")
            rows = d.get("positions") if isinstance(d, dict) else None
            if not rows:
                return
            fresh = 0
            for p in rows:
                posted = _day(p.get("t_create") or p.get("t_update"))
                fresh += ctx.is_fresh(posted)
                url = p.get("canonicalPositionUrl")
                card = dict(source="Netflix Careers", ats="Eightfold", company="Netflix", title=p.get("name"), url=url,
                            posted=posted, location=" | ".join(p.get("locations") or [p.get("location") or ""]),
                            remote="remote" in str(p.get("work_location_option")))
                if not url or not ctx.first_time(url) or not ctx.wants(card):
                    continue
                x = ctx.http.json(f"{api}/{p.get('id')}?domain=netflix.com")
                if not isinstance(x, dict):
                    continue
                card.update(jd=strip_html(x.get("job_description")), apply_url=url,
                            job_id=str(p.get("display_job_id") or ""))
                ctx.submit(card)
            if not fresh:
                return

    fan_out(ctx, search, BIGCO_QUERIES, 3)


# Amazon, Apple and Google career sites (plain HTTP, public pages their own search UIs use)
AMAZON_QUERIES = ["applied scientist", "machine learning engineer", "data scientist", "AI engineer", "generative AI"]
AMAZON_BAY = ["Santa Clara", "Sunnyvale", "San Francisco", "Palo Alto", "East Palo Alto", "Cupertino", "San Jose",
              "Mountain View"]


def _amazon_day(text):
    """'December  4, 2026' -> '2026-12-04' ('' if unreadable)."""
    try:
        return time.strftime("%Y-%m-%d", time.strptime(" ".join(str(text or "").split()), "%B %d, %Y"))
    except ValueError:
        return ""


def _amazon_card(j):
    """Full card from one amazon.jobs search.json row (the list already carries the whole posting)."""
    places, kinds = [], set()
    for raw in j.get("locations") or []:
        try:
            x = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            continue
        if isinstance(x, dict):
            places.append(x.get("normalizedLocation") or x.get("location") or "")
            kinds.add(str(x.get("type") or "").upper())
    where = " | ".join(dict.fromkeys(filter(None, places))) or j.get("normalized_location") or j.get("location") or ""
    rid = str(j.get("id_icims") or "")
    url = f"https://www.amazon.jobs/en/jobs/{rid}"
    pref = j.get("preferred_qualifications") or ""
    # pay is appended to the preferred qualifications, one line per location ("USA, CA, Sunnyvale - 1 - 2 USD annually")
    pay = [strip_html(p) for p in re.split(r"<br\s*/?>", pref) if re.search(r"\d[\d,.]* USD", p)]
    jd = "\n".join(filter(None, [j.get("description"), "<p>Basic Qualifications</p>", j.get("basic_qualifications"),
                                 "<p>Preferred Qualifications</p>", pref]))
    return dict(source="Amazon Jobs", ats="Amazon Jobs", company="Amazon", title=(j.get("title") or "").strip(),
                url=url, posted=_amazon_day(j.get("posted_date")), location=where,
                remote=bool(kinds & {"REMOTE", "VIRTUAL"}) or "virtual" in where.lower(),
                workplace=" ".join(sorted(k.lower() for k in kinds if k)), pay_text=" ; ".join(pay),
                jd=strip_html(jd), apply_url=url, job_type=j.get("job_schedule_type") or "", job_id=rid)


def amazon(ctx):
    """amazon.jobs search.json: Bay Area offices first, then the whole US (catches virtual/remote listings)."""
    api = "https://www.amazon.jobs/en/search.json"
    bay = "".join("&normalized_city_name%5B%5D=" + urllib.parse.quote(c)
                  for c in (W.config().get("local_area") or {}).get("cities", AMAZON_BAY))
    areas = ((bay,) if bay else ()) + ("&normalized_country_code%5B%5D=USA",)

    def search(task):
        q, area = task
        for offset in range(0, 300, 100):
            d = ctx.http.json(f"{api}?base_query={urllib.parse.quote(q)}&result_limit=100&offset={offset}"
                              f"&sort=recent{area}")
            rows = d.get("jobs") if isinstance(d, dict) else None
            if not rows:
                return
            fresh = 0
            for j in rows:
                card = _amazon_card(j)
                fresh += ctx.is_fresh(card["posted"])
                if not card["job_id"] or not ctx.first_time(card["url"]) or not ctx.wants(card):
                    continue
                ctx.submit(card)
            if not fresh or len(rows) < 100:
                return

    fan_out(ctx, search, [(q, a) for a in areas for q in AMAZON_QUERIES], 2)


def _router_data(page):
    """loaderData of a page's server-rendered __staticRouterHydrationData ({} if absent)."""
    m = re.search(r"__staticRouterHydrationData = JSON\.parse\((\".*?\")\);", page or "", re.S)
    try:
        return json.loads(json.loads(m.group(1))).get("loaderData") or {} if m else {}
    except (ValueError, AttributeError):
        return {}


def _apple_detail(info, card):
    """Fill a card from jobs.apple.com details jobsData."""
    places = [", ".join(filter(None, (p.get("name"), p.get("stateProvince"), p.get("countryName"))))
              for p in info.get("locations") or [] if isinstance(p, dict)]
    pay = [f.get("content") or "" for foot in info.get("postingFooters") or []
           for f in ((foot.get("localizations") or {}).get("en_US") or []) if isinstance(f, dict)]
    parts = [info.get("jobSummary"), info.get("description"), "Responsibilities", info.get("responsibilities"),
             "Minimum Qualifications", info.get("minimumQualifications"),
             "Preferred Qualifications", info.get("preferredQualifications")] + pay
    card.update(location=" | ".join(filter(None, places)) or card.get("location", ""),
                remote=bool(info.get("homeOffice")) or card.get("remote", False),
                jd=strip_html("\n".join(str(p) for p in parts if p)), pay_text=strip_html(" ".join(pay)),
                apply_url=card["url"], job_type=info.get("employmentType") or "",
                job_id=str(info.get("jobNumber") or info.get("positionId") or ""))
    return card


def apple(ctx):
    """jobs.apple.com search pages (server-rendered JSON), newest first, US-wide."""
    base = "https://jobs.apple.com/en-us"

    def search(q):
        for page in range(1, 6):
            data = _router_data(ctx.http.get(f"{base}/search?search={urllib.parse.quote(q)}&sort=newest"
                                             f"&location=united-states-USA&page={page}"))
            rows = (data.get("search") or {}).get("searchResults") or []
            if not rows:
                return
            merged = {}  # one row per location: merge them so a Bay Area office is not hidden behind another city
            for r in rows:
                pid = str(r.get("positionId") or "")
                m = merged.setdefault(pid, dict(r, locations=[]))
                m["locations"] = m["locations"] + (r.get("locations") or [])
            fresh = 0
            for pid, r in merged.items():
                posted = str(r.get("postDateInGMT") or "")[:10]
                fresh += ctx.is_fresh(posted)
                url = f"{base}/details/{pid}/{r.get('transformedPostingTitle') or ''}"
                names = [p.get("name") or "" for p in r["locations"] if isinstance(p, dict)]
                card = dict(source="Apple Jobs", ats="Apple Jobs", company="Apple", title=r.get("postingTitle"),
                            url=url, posted=posted, location=" | ".join(dict.fromkeys(filter(None, names))),
                            remote=bool(r.get("homeOffice")))
                if not pid or not ctx.first_time(url) or not ctx.wants(card):
                    continue
                info = (_router_data(ctx.http.get(url)).get("jobDetails") or {}).get("jobsData")
                if isinstance(info, dict):
                    ctx.submit(_apple_detail(info, card))
            if not fresh:
                return

    fan_out(ctx, search, ['"' + q + '"' for q in BIGCO_QUERIES], 2)


GOOGLE_AREAS = ["United States", "Mountain View, CA, USA", "Sunnyvale, CA, USA", "San Francisco, CA, USA"]


def _google_jobs(page):
    """Job rows of a careers results page (the AF_initDataCallback 'ds:1' payload)."""
    m = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel: \{\}\}\);</script>", page or "", re.S)
    try:
        d = json.loads(m.group(1)) if m else None
    except ValueError:
        return []
    return [j for j in (d[0] or []) if isinstance(j, list) and len(j) > 12] if isinstance(d, list) and d else []


def _google_card(j, base):
    def text(i):
        v = j[i] if len(j) > i else None
        return v[1] if isinstance(v, list) and len(v) > 1 and isinstance(v[1], str) else ""
    jid = str(j[0])
    slug = re.sub(r"[^a-z0-9]+", "-", str(j[1] or "").lower()).strip("-")
    url = f"{base}/{jid}-{slug}"
    places = [p[0] for p in (j[9] or []) if isinstance(p, list) and p]
    about = text(10)
    pay = re.findall(r"US:\s*\$[\d,]+\s*-\s*\$[\d,]+[^<]*", about)
    created = j[12][0] if isinstance(j[12], list) and j[12] else None
    where = " | ".join(places)
    return dict(source="Google Careers", ats="Google Careers", company=j[7] or "Google", title=j[1], url=url,
                posted=_day(created) if created else "", location=where, remote=bool(_REMOTE_WORD.search(where)),
                pay_text=" ; ".join(pay), jd=strip_html("\n".join(filter(None, [
                    about, "<p>Responsibilities</p>", text(3), "<p>Qualifications</p>", text(4)]))),
                apply_url=url, job_type="", job_id=jid)


_REMOTE_WORD = re.compile(r"\bremote\b", re.I)


def google(ctx):
    """google.com/about/careers results, newest first. robots.txt disallows the '&page=' result pages for generic
    agents, so only page 1 of each search is read (more queries/areas instead of paging)."""
    base = "https://www.google.com/about/careers/applications/jobs/results"

    def search(task):
        q, where = task
        page = ctx.http.get(f"{base}?q={urllib.parse.quote(q)}&location={urllib.parse.quote(where)}"
                            f"&target_level=ADVANCED&sort_by=date")
        for j in _google_jobs(page if isinstance(page, str) else ""):
            card = _google_card(j, base)
            if not ctx.first_time(card["url"]) or not ctx.wants(card):
                continue
            ctx.submit(card)

    fan_out(ctx, search, [(q, a) for a in GOOGLE_AREAS for q in BIGCO_QUERIES + ["research scientist"]], 2)


# ------------------------------------------------------------------ added platforms (company lists: boards_extra.json)
# VC boards list postings under brand or acquired-company names: the apply link usually shows the real employer
_EMPLOYER_IN_URL = [re.compile(x, re.I) for x in (
    r"(?:greenhouse\.io/(?!embed)|jobs\.ashbyhq\.com/|jobs\.lever\.co/|apply\.workable\.com/(?!j/)|jobs\.gem\.com/|"
    r"smartrecruiters\.com/|ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?)([\w-]+)/",
    r"remote\.com/jobs/([\w-]+?)-c\w+/",
    r"linkedin\.com/jobs/view/[\w%-]*?-at-([\w%-]+?)-\d+",
    r"//(?:careers-|jobs-)?([\w-]+)\.(?:wd\d+\.myworkdayjobs|eightfold|icims|avature|recruitee|bamboohr|breezy|"
    r"applytojob|teamtailor)\.")]
_SHARED_HOSTS = set("""linkedin greenhouse ashbyhq lever myworkdayjobs myworkdaysite oraclecloud icims ultipro ukg adp
paylocity paycomonline dayforcehcm successfactors jobvite taleo eightfold smartrecruiters workable rippling bamboohr
breezy gem dover applytojob recruitee teamtailor personio avature phenompeople notion ycombinator wellfound getro
pinpointhq comeet zohorecruit freshteam kula polymer join recruiterbox clearcompany hrmdirect brassring remote grnh bit
tinyurl typeform""".split())


def employer_from_url(url):
    """Employer slug readable from an apply link ('' when the link does not show it)."""
    for rx in _EMPLOYER_IN_URL:
        m = rx.search(url or "")
        if m:
            return m.group(1)
    labels = urllib.parse.urlsplit(url or "").netloc.lower().split(".")
    return labels[-2] if len(labels) > 1 and labels[-2] not in _SHARED_HOSTS else ""


def real_employer(listed, url, aliases):
    """The listed company name, replaced when the apply link or the alias table names a different employer."""
    slug = employer_from_url(url)
    a, b = (re.sub(r"[^a-z0-9]", "", x.lower()) for x in (slug, listed or ""))
    known = aliases.get(a) or aliases.get(b)
    if known:
        return known
    # related names share a start ("meta" / "metacareers"); "Simility, a PayPal Service" -> PayPal does not
    return pretty(slug) if a and b and not (a.startswith(b) or b.startswith(a)) else listed


def _hydration(page):
    """__NEXT_DATA__ initialState of a server-rendered Getro page ({} if absent)."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        return json.loads(m.group(1))["props"]["pageProps"]["initialState"] if m else {}
    except (ValueError, KeyError, TypeError):
        return {}


def _robots_delay(text):
    """Seconds between requests a robots.txt asks of generic agents; None if it shuts us (or AI agents) out."""
    rp = urllib.robotparser.RobotFileParser()
    rp.parse((text or "").splitlines())
    if not all(rp.can_fetch(a, "https://board/jobs") for a in ("*", "ClaudeBot", "Claude-User", "anthropic-ai")):
        return None
    return max(1.0, float(rp.crawl_delay("*") or 1))


GETRO_QUERIES = ["staff machine learning", "senior machine learning", "senior data scientist", "staff data scientist",
                 "staff AI engineer", "senior AI engineer", "principal machine learning", "principal data scientist",
                 "applied scientist", "forward deployed engineer"]


GETRO_FIELDS = ("url", "organization", "locations", "workMode", "description", "title", "id", "postedAt", "createdAt",
                "employmentTypes", "closedAt", "deactivatedAt", "status", "compensationPublic",
                "compensationCurrency", "compensationAmountMinCents", "compensationAmountMaxCents",
                "compensationPeriod")


def vc(ctx, hosts, aliases=None):
    """VC portfolio boards (Getro). Only their own server-rendered pages and sitemaps are read (api.getro.com
    disallows robots); every board's robots.txt crawl delay is honoured."""
    def listing(host):
        """(delay, [(lastmod, url, title)] newest first) of recent target-title postings on one board."""
        robots = ctx.http.get(f"https://{host}/robots.txt", timeout=12)
        if robots is None:
            return 0, []
        delay = 1.0 if robots is GONE else _robots_delay(robots)
        if delay is None:
            ctx.error(f"vc: {host} disallows robots, skipped")
            return 0, []
        ctx.http.spacing[host] = delay
        found = {}

        def add(url, mod, title):
            m = re.search(r"/jobs/(\d+)-", url)
            if m and ctx.is_target(title) and ctx.is_fresh(mod):
                found[m.group(1)] = (mod, url, title)

        index = ctx.http.get(f"https://{host}/sitemap.xml", timeout=30)
        maps = re.findall(r"<loc>\s*([^<\s]*sitemap_jobs[^<\s]*)\s*</loc>", index) if isinstance(index, str) else []
        for url in maps:
            x = ctx.http.get(url, timeout=40)
            if isinstance(x, str):
                for u, mod in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>(?:(?!</url>).)*?<lastmod>([^<]+)</lastmod>", x, re.S):
                    slug = re.search(r"/companies/[^/]+/jobs/\d+-([^/?#]+)", u)
                    if slug:
                        add(u, mod[:10], slug.group(1).replace("-", " "))
        if not maps:
            us = urllib.parse.quote(base64.b64encode(b'{"searchable_locations":["United States"]}').decode())
            # smaller boards publish no job sitemap: use their search page (fewer queries where the delay is long)
            for q in GETRO_QUERIES[:None if delay <= 1 else 3]:
                h = ctx.http.get(f"https://{host}/jobs?q={urllib.parse.quote_plus(q)}&filter={us}", timeout=30)
                if not isinstance(h, str):
                    break
                for j in (_hydration(h).get("jobs") or {}).get("found") or []:
                    org = (j.get("organization") or {}).get("slug")
                    if org and j.get("slug"):
                        add(f"https://{host}/companies/{org}/jobs/{j['slug']}", _day(j.get("createdAt")), j.get("title"))
        return delay, sorted(found.values(), reverse=True)

    def board(host):
        delay, queue = listing(host)

        def drain(_):
            while queue and not ctx.stop.is_set() and host not in ctx.http.dead:
                try:
                    mod, url, title = queue.pop(0)
                except IndexError:
                    return
                if not ctx.first_time("getro:" + re.search(r"/jobs/(\d+)-", url).group(1)):
                    continue  # already taken from another board
                org = re.search(r"/companies/([^/]+)/", url).group(1)
                org = pretty(re.sub(r"(-\d+)?(-[0-9a-f]{8}-[0-9a-f-]{27})?$", "", org))
                card = dict(source="VC boards", ats="Unconfirmed", company=org, title=title, url=url, posted=mod)
                if not ctx.wants(card, location_known=False):
                    continue
                key = "getro:" + re.search(r"/jobs/(\d+)-", url).group(1)
                j = ctx.cache.get(key)
                if j is None:
                    page = ctx.http.get(url, timeout=30)
                    j = (_hydration(page).get("jobs") or {}).get("currentJob") if isinstance(page, str) else None
                    if not j:
                        continue
                    j = {k: j[k] for k in GETRO_FIELDS if k in j}
                    if j.get("description"):
                        ctx.cache.put(key, j)
                link = j.get("url") or url
                link = re.sub(r"([?&])(utm_\w+|gh_src|source|ref)=[^&#]*", r"\1", link).rstrip("?&")
                listed = (j.get("organization") or {}).get("name") or org
                company = real_employer(listed, link, aliases or {})
                if company != listed and ctx.seen.check(company, j.get("title"), link):
                    with ctx.lock:
                        ctx.drops["seen_under_board_name"] += 1
                    continue
                places = [p.get("name", "") if isinstance(p, dict) else str(p) for p in j.get("locations") or []]
                mode = str(j.get("workMode") or "")
                jd = strip_html(j.get("description"))
                card.update(company=company, title=j.get("title") or title, url=link, apply_url=link,
                            ats=ats_of(link, "Company site"), jd=jd, job_id=str(j.get("id") or ""),
                            posted=_day(j.get("postedAt") or j.get("createdAt")) or mod, remote=mode == "remote",
                            workplace={"hybrid": "hybrid", "on_site": "on-site"}.get(mode, ""),
                            location=" | ".join(filter(None, places + (["Remote"] if mode == "remote" else []))),
                            job_type=" ".join(map(str, j.get("employmentTypes") or [])),
                            closed=bool(j.get("closedAt") or j.get("deactivatedAt"))
                            or j.get("status") not in (None, "active"))
                _, hi, hourly = salary(jd)
                if not (hi or hourly) and j.get("compensationPublic") and j.get("compensationCurrency") == "USD":
                    lo, top = ((_num(j.get(f"compensationAmount{k}Cents")) or 0) / 100 for k in ("Min", "Max"))
                    if top and j.get("compensationPeriod") == "year":
                        card["salary_min"], card["salary_max"] = lo or None, top
                    elif top and j.get("compensationPeriod") == "hour":
                        card["pay_text"] = f"${top:.2f}/hr"
                ctx.submit(card)

        # pages answer slowly, so a 1s-delay board gets 3 readers; Http spacing still starts requests one delay apart
        if queue:
            readers = 3 if delay <= 1 else 1
            fan_out(ctx, drain, range(readers), readers)

    fan_out(ctx, board, hosts, len(hosts) or 1)


def eightfold(ctx, sites):
    """Large employers on Eightfold career sites (robots.txt allows /api/pcsx)."""
    def site(t):
        host, domain, name = t
        api = f"https://{host}/api/pcsx/"
        ctx.http.spacing[host] = 1.0
        for q in BIGCO_QUERIES:
            for start in range(0, 60, 10):
                d = ctx.http.json(f"{api}search?domain={domain}&query={urllib.parse.quote(q)}"
                                  f"&location=United%20States&start={start}&sort_by=timestamp", tries=2)
                rows = ((d or {}).get("data") or {}).get("positions") if isinstance(d, dict) else None
                if not rows:
                    if d is None and start == 0:
                        return  # refused or unreachable: leave this site alone
                    break
                fresh = 0
                for p in rows:
                    posted = _day(p.get("postedTs"))
                    fresh += ctx.is_fresh(posted)
                    url = f"https://{host}/careers/job/{p.get('id')}"
                    card = dict(source="Eightfold", ats="Eightfold", company=name, title=p.get("name"), url=url,
                                posted=posted, workplace=p.get("workLocationOption") or "",
                                location=" | ".join(p.get("standardizedLocations") or p.get("locations") or []))
                    card["remote"] = "remote" in card["workplace"]
                    if not ctx.first_time(url) or not ctx.wants(card):
                        continue
                    x = ctx.http.json(f"{api}position_details?position_id={p.get('id')}&domain={domain}&hl=en", tries=2)
                    info = (x or {}).get("data") if isinstance(x, dict) else None
                    if not info:
                        continue
                    link = ((info.get("positionUserActions") or {}).get("applyAction") or {}).get("applyUrl") or url
                    kind = info.get("efcustomTextTimeType") or info.get("efcustomTextEmploymentType")
                    where = (info.get("locations") or []) + (info.get("standardizedLocations") or [])
                    card.update(location=" | ".join(where) or card["location"], apply_url=link,
                                ats=ats_of(link, "Eightfold"), jd=strip_html(info.get("jobDescription")),
                                job_type=" ".join(kind) if isinstance(kind, list) else str(kind or ""),
                                job_id=str(info.get("displayJobId") or ""))
                    ctx.submit(card)
                if not fresh:
                    break

    fan_out(ctx, site, sites, 4)


def oracle(ctx, sites):
    """Oracle Recruiting Cloud candidate-experience sites (the public REST feed their own career pages use)."""
    def site(t):
        host, number, name = t
        api = f"https://{host}/hcmRestApi/resources/latest/"
        ctx.http.spacing[host] = 0.4
        for q in BIGCO_QUERIES:
            for offset in range(0, 100, 25):
                d = ctx.http.json(f"{api}recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
                                  f"&finder=findReqs;siteNumber={number},keyword=%22{urllib.parse.quote(q)}%22,limit=25,"
                                  f"offset={offset},sortBy=POSTING_DATES_DESC", tries=2, timeout=30)
                items = d.get("items") if isinstance(d, dict) else None
                rows = (items or [{}])[0].get("requisitionList") or []
                if not rows:
                    if d is None and offset == 0:
                        return
                    break
                fresh = 0
                for p in rows:
                    rid, posted = str(p.get("Id") or ""), str(p.get("PostedDate") or "")[:10]
                    fresh += ctx.is_fresh(posted)
                    url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{number}/job/{rid}"
                    places = [p.get("PrimaryLocation") or ""]
                    places += [s.get("Name", "") for s in p.get("secondaryLocations") or []]
                    card = dict(source="Oracle Cloud", ats="Oracle Cloud", company=name, title=p.get("Title"), url=url,
                                posted=posted, location=" | ".join(filter(None, places)),
                                workplace=p.get("WorkplaceType") or "")
                    if not ctx.first_time(url) or not ctx.wants(card):
                        continue
                    x = ctx.http.json(f"{api}recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;"
                                      f"Id=%22{rid}%22,siteNumber={number}", tries=2, timeout=30)
                    info = ((x or {}).get("items") or [None])[0] if isinstance(x, dict) else None
                    if not info:
                        continue
                    parts = [info.get(k) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr")]
                    if info.get("ExternalQualificationsStr"):
                        parts += ["<p>Qualifications</p>", info["ExternalQualificationsStr"]]
                    parts += [f"<p>{f.get('Prompt')}: {f.get('Value')}</p>"
                              for f in info.get("requisitionFlexFields") or []]
                    card.update(jd=strip_html("\n".join(filter(None, parts))), apply_url=url, job_id=rid,
                                job_type=info.get("JobSchedule") or "",
                                workplace=info.get("WorkplaceType") or card["workplace"])
                    ctx.submit(card)
                if not fresh:
                    break

    fan_out(ctx, site, sites, 6)


def workable(ctx, slugs):
    ctx.http.spacing["apply.workable.com"] = 0.6

    def board(slug):
        d = ctx.http.json(f"https://apply.workable.com/api/v1/widget/accounts/{urllib.parse.quote(slug)}?details=true",
                          tries=2)
        if d is GONE:
            return ctx.board("wk", slug, gone=True)
        if not isinstance(d, dict):
            return
        hits = 0
        for j in d.get("jobs", []):
            places = [", ".join(filter(None, (x.get("city"), x.get("region"), x.get("country"))))
                      for x in j.get("locations") or [] if isinstance(x, dict)] or \
                     [", ".join(filter(None, (j.get("city"), j.get("state"), j.get("country"))))]
            card = dict(source="Workable", ats="Workable", company=d.get("name") or pretty(slug), title=j.get("title"),
                        location=" | ".join(filter(None, places)), remote=bool(j.get("telecommuting")),
                        posted=str(j.get("published_on") or "")[:10], url=j.get("url"),
                        job_type=j.get("employment_type") or "")
            hits += ctx.is_target(card["title"])
            if not ctx.wants(card):
                continue
            card.update(jd=strip_html(j.get("description")), apply_url=j.get("application_url") or card["url"],
                        job_id=j.get("shortcode"))
            ctx.submit(card)
        ctx.board("wk", slug, hits=hits)

    fan_out(ctx, board, slugs, 4)


def rippling(ctx, slugs):
    ctx.http.spacing["api.rippling.com"] = 0.25

    def board(slug):
        base = f"https://api.rippling.com/platform/api/ats/v1/board/{urllib.parse.quote(slug)}/jobs"
        d = ctx.http.json(base, tries=2)
        if d is GONE:
            return ctx.board("rp", slug, gone=True)
        if not isinstance(d, list):
            return
        rows, hits = {}, 0
        for j in d:  # one row per location
            r = rows.setdefault(j.get("uuid"), dict(j, places=[]))
            r["places"].append((j.get("workLocation") or {}).get("label") or "")
        for uid, j in rows.items():
            card = dict(source="Rippling", ats="Rippling", company=pretty(slug), title=j.get("name"),
                        location=" | ".join(filter(None, j["places"])), url=j.get("url"))
            hits += ctx.is_target(card["title"])
            if not ctx.wants(card, location_known=False):
                continue
            x = ctx.http.json(f"{base}/{uid}", tries=2)
            if not isinstance(x, dict):
                continue
            text = x.get("description") or {}
            places = [str(p) for p in x.get("workLocations") or []] or j["places"]
            card.update(company=x.get("companyName") or card["company"], location=" | ".join(places),
                        remote=any("remote" in p.lower() for p in places), posted=str(x.get("createdOn") or "")[:10],
                        jd=strip_html("\n".join(str(text.get(k) or "") for k in ("role", "company"))
                                      if isinstance(text, dict) else str(text)),
                        apply_url=card["url"], job_id=uid,
                        job_type=str((x.get("employmentType") or {}).get("id") or ""))
            pay = [r for r in x.get("payRangeDetails") or [] if r.get("currency", "USD") == "USD"
                   and "year" in str(r.get("frequency", "")).lower()]
            if pay:
                card["salary_min"] = min(_num(r.get("rangeStart")) or 0 for r in pay) or None
                card["salary_max"] = max(_num(r.get("rangeEnd")) or 0 for r in pay) or None
            ctx.submit(card)
        ctx.board("rp", slug, hits=hits)

    fan_out(ctx, board, slugs, 6)


# ------------------------------------------------------------------ find the real ATS link for aggregator-only jobs
def resolve_ats(http, job):
    """Look for the same title on the company's public Greenhouse/Ashby/Lever board. Mutates job on success."""
    words = re.findall(r"[a-z0-9]+", re.sub(r"\b(inc|llc|ltd|corp|co)\b\.?", " ", (job["company"] or "").lower()))
    if not words:
        return False
    want = norm_title(job["job_title"])
    for slug in dict.fromkeys(["".join(words), "-".join(words)]):
        for ats, url, rows, title, link in (
                ("Greenhouse", "https://boards-api.greenhouse.io/v1/boards/{}/jobs", "jobs", "title", "absolute_url"),
                ("Ashby", "https://api.ashbyhq.com/posting-api/job-board/{}", "jobs", "title", "applyUrl"),
                ("Lever", "https://api.lever.co/v0/postings/{}?mode=json", None, "text", "applyUrl")):
            d = http.json(url.format(slug), tries=1, timeout=10)
            if not isinstance(d, (dict, list)):
                continue
            for p in (d.get(rows, []) if rows else d):
                if norm_title(p.get(title)) == want:
                    job.update(detected_ats=ats, direct_apply_url=p.get(link))
                    return True
    return False
