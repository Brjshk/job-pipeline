"""Market Intel, news-only. No scoring model: recent tech news -> HOT (hiring / AI investment)
and AVOID (layoffs) company lists in hot_list.json, which search.py reads.

  python news.py fetch            # pulls RSS from tech news sites, prints numbered relevant headlines
  python news.py build picks.json # picks = {"hot": {"Company": [ids]}, "avoid": {"Company": [ids]}}

No browser, no per-company research. Fetch ~15-25 s, build < 1 s."""
import json, os, re, sys, html, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402
DATA = W.DATA
NEWS = os.path.join(DATA, "news.json")
OUT = os.path.join(W.DATA, "hot_list.json")
sys.path.insert(0, os.path.join(os.path.dirname(SKILL), "job-hunter-senior-ai-ds", "scripts"))
import rules  # noqa: E402  (norm_company = the key search.py looks up)

DAYS = 30          # news window; picks older than this drop out of hot_list.json on the next build
CAP = 70           # max headlines shown per kind (newest first) - keeps the agent's read small
STOP = {"the", "and", "for", "with", "its", "after", "amid", "more", "than", "from", "into", "jobs", "job", "cuts",
        "layoffs", "layoff", "raises", "funding", "tech", "company", "says", "new", "over", "about", "what"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"

FEEDS = {
    "TechCrunch": "https://techcrunch.com/feed/",
    "TechCrunch layoffs": "https://techcrunch.com/tag/layoffs/feed/",
    "TechCrunch AI": "https://techcrunch.com/category/artificial-intelligence/feed/",
    "GeekWire": "https://www.geekwire.com/feed/",
    "CNBC Tech": "https://www.cnbc.com/id/19854910/device/rss/rss.html",
    "SiliconANGLE": "https://siliconangle.com/feed/",
    "Business Insider": "https://feeds.businessinsider.com/custom/all",
    "The Register": "https://www.theregister.com/headlines.atom",
    "Crunchbase News": "https://news.crunchbase.com/feed/",
    "The Verge": "https://www.theverge.com/rss/index.xml",
}
QUERIES = [  # aggregated news search across many outlets (Reuters, Bloomberg, WSJ, Fortune, ...)
    "tech layoffs", "layoffs AI engineers data scientists", "company cuts jobs AI restructuring",
    "hiring AI engineers expansion", "data science team hiring", "AI investment billion hiring",
    "AI startup raises funding hiring", "machine learning jobs hiring spree",
]
for q in QUERIES:
    FEEDS["Google News: " + q] = ("https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
                                  + urllib.parse.quote(q + " when:14d"))
    FEEDS["Bing News: " + q] = "https://www.bing.com/news/search?format=rss&q=" + urllib.parse.quote(q)

LAYOFF = re.compile(r"\b(lay(s|ing)?[ -]?offs?|laid off|job cuts?|cuts? (\d[\d,]* )?(jobs|staff|workers|employees|roles|positions)|"
                    r"slash(es|ing)? (jobs|staff|workforce)|downsiz|restructur|workforce reduction|eliminat\w* (\d[\d,]* )?(jobs|roles|positions))", re.I)
HIRING = re.compile(r"\b(hiring|hires|to hire|recruit|headcount|new jobs|add(s|ing)? \d[\d,]* (jobs|employees|engineers)|"
                    r"rais(es|ed|ing) \$|funding|series [a-f]\b|valuation|invest(s|ing|ment)? (\$|billion|in ai)|"
                    r"expan(d|ds|sion)|new (ai|research) (lab|hub|center|office))", re.I)
TECHY = re.compile(r"\b(ai|a\.i\.|artificial intelligence|machine learning|ml|data|tech|software|engineer|cloud|chip|"
                   r"startup|llm|genai|model|robot|cyber|saas|platform)\w*", re.I)


def _get(item):
    name, url = item
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        return name, urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
    except Exception as e:  # one dead feed never stops the run
        return name, "ERROR " + str(e)[:60]


def _txt(s):
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s or "", flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _date(s):
    for f in (parsedate_to_datetime, lambda x: datetime.fromisoformat(x.replace("Z", "+00:00"))):
        try:
            d = f(s.strip())
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None


def parse(src, xml):
    for block in re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", xml, re.S):
        tag = lambda t: (re.search(rf"<{t}\b[^>]*>(.*?)</{t}>", block, re.S) or [None, ""])[1]
        link = _txt(tag("link")) or (re.search(r'<link[^>]+href="([^"]+)"', block) or [None, ""])[1]
        title = _txt(tag("title"))
        desc = _txt(tag("description") or tag("summary"))[:200]
        d = _date(_txt(tag("pubDate") or tag("published") or tag("updated")))
        if title and link:
            yield {"title": title, "desc": desc, "url": html.unescape(link.strip()), "src": src.split(":")[0],
                   "date": d}


def fetch():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with ThreadPoolExecutor(12) as ex:
        pages = list(ex.map(_get, FEEDS.items()))
    cutoff = datetime.now(timezone.utc) - timedelta(days=DAYS)
    dead = [n for n, x in pages if x.startswith("ERROR")]
    raw = [it for name, xml in pages for it in parse(name, xml)]
    raw.sort(key=lambda x: x["date"] or cutoff, reverse=True)
    kept = {"layoff": [], "hiring": []}
    for it in raw:
        it["title"] = re.sub(r"\s+[-|]\s+[^-|]{2,45}$", "", it["title"])  # drop " - Outlet Name" suffix
        text = it["title"] + " " + it["desc"]
        if it["date"] and it["date"] < cutoff:
            continue
        kind = "layoff" if LAYOFF.search(text) else "hiring" if HIRING.search(text) else None
        if not kind or not TECHY.search(text) or len(kept[kind]) >= CAP:
            continue
        words = set(re.findall(r"[a-z0-9$]{3,}", it["title"].lower())) - STOP
        if any(len(words & w) >= 0.5 * min(len(words), len(w)) for w, _ in kept[kind]):
            continue  # same story from another outlet
        it["kind"] = kind
        it["date"] = it["date"].strftime("%Y-%m-%d") if it["date"] else ""
        kept[kind].append((words, it))
    items = [it for kind in ("layoff", "hiring") for _, it in kept[kind]]
    for i, it in enumerate(items, 1):
        it["id"] = i
    os.makedirs(DATA, exist_ok=True)
    json.dump({"fetched_at": datetime.now().isoformat(timespec="seconds"), "items": items},
              open(NEWS, "w", encoding="utf-8"), indent=1)
    print(f"{len(items)} relevant headlines, last {DAYS} days, {len(FEEDS) - len(dead)}/{len(FEEDS)} feeds ok"
          + (f" (dead: {', '.join(dead)})" if dead else ""))
    for kind in ("layoff", "hiring"):
        print(f"\n== {kind.upper()} ==")
        for it in items:
            if it["kind"] == kind:
                print(f"{it['id']} | {it['date'][5:] or '?'} | {it['title'][:150]}")


def build(picks_path):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    news = {it["id"]: it for it in json.load(open(NEWS, encoding="utf-8"))["items"]}
    picks = json.load(open(picks_path, encoding="utf-8"))
    today = datetime.now().strftime("%Y-%m-%d")
    cutoff = (datetime.now() - timedelta(days=DAYS)).strftime("%Y-%m-%d")
    rows, bad = {}, []
    for tier in ("avoid", "hot"):  # avoid first: a company with layoff news stays avoid even if also hiring
        for company, ids in (picks.get(tier) or {}).items():
            k = rules.norm_company(company)
            ev = [news[i] for i in ids if i in news]
            if not k or not ev:
                bad.append(f"{tier}: {company} {ids}")
                continue
            if k in rows:
                continue
            ev.sort(key=lambda x: x["date"], reverse=True)
            rows[k] = {"name": company.strip(), "key": k, "tier": tier, "date": ev[0]["date"] or today,
                       "reason": ev[0]["title"][:160], "url": ev[0]["url"], "source": ev[0]["src"]}
    old = json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}
    kept = 0
    for r in old.get("companies", []):  # carry recent picks from earlier news runs (not the old scored list)
        if r.get("key") and r["key"] not in rows and r.get("source") and r.get("date", "") >= cutoff:
            rows[r["key"]] = r
            kept += 1
    by_date = sorted(rows.values(), key=lambda r: r["date"], reverse=True)
    comps = [r for r in by_date if r["tier"] == "hot"] + [r for r in by_date if r["tier"] == "avoid"]
    hot = [r["name"] for r in comps if r["tier"] == "hot"]
    avoid = [r["name"] for r in comps if r["tier"] == "avoid"]
    json.dump({"generated_at": datetime.now().isoformat(timespec="seconds"),
               "purpose": "Recent tech news: HOT = hiring / AI-DS investment (crawl first), AVOID = layoffs (crawl last)",
               "method": f"news-only, last {DAYS} days, layoff news wins over hiring news",
               "counts": {"hot": len(hot), "warm": 0, "avoid": len(avoid)},
               "hot": hot, "warm": [], "avoid": avoid, "companies": comps},
              open(OUT, "w", encoding="utf-8"), indent=1)
    print(f"hot_list.json: hot {len(hot)}, avoid {len(avoid)} ({kept} carried from earlier runs) -> {OUT}")
    W.log("Market news", f"{len(hot)} companies hiring or investing, {len(avoid)} with layoffs")
    for r in comps:
        print(f"{r['tier'].upper():5} | {r['name']} | {r['date']} | {r['reason'][:110]}")
    if bad:
        print("REJECTED (unknown id or empty name): " + "; ".join(bad))


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "fetch":
        fetch()
    elif len(sys.argv) >= 3 and sys.argv[1] == "build":
        build(sys.argv[2])
    else:
        print(__doc__)
