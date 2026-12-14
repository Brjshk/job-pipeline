"""Platforms that only render in a real browser, read in parallel tabs (visible Chromium window, no logins).

Used by search.py as source "browser". Read-only: opens listing and posting pages, never signs in, applies or
clicks through bot checks - a site that shows a challenge or a 403/429 is abandoned for the run.
Needs: pip install playwright && python -m playwright install chromium
"""
import asyncio
import json
import re
import urllib.parse

from rules import W, strip_html, title_reason

CHALLENGE = re.compile(r"just a moment|verify you are human|attention required|access denied|unusual traffic|"
                       r"security check|you have been blocked", re.I)
WELLFOUND_ROLES = ["machine-learning-engineer", "data-scientist", "artificial-intelligence-engineer",
                   "ai-engineer", "software-engineer"]
META_QUERIES = ["machine learning", "data scientist", "AI engineer", "applied scientist", "research scientist"]


def listing_pages():
    for role in WELLFOUND_ROLES:
        for page in (1, 2, 3):
            suffix = f"?page={page}" if page > 1 else ""
            yield "wellfound", f"https://wellfound.com/role/r/{role}{suffix}", r"wellfound\.com/jobs/\d+"
            near = (W.config().get("local_area") or {}).get("wellfound_slug", "san-francisco-bay-area")
            if near:
                yield "wellfound", f"https://wellfound.com/role/l/{role}/{near}{suffix}", r"wellfound\.com/jobs/\d+"
    for q in META_QUERIES:
        yield ("meta", "https://www.metacareers.com/jobs?q=" + urllib.parse.quote(q) + "&sort_by_new=true",
               r"job_details/\d+")


def _places(ld):
    places = ld.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    out = []
    for p in places:
        a = p.get("address") or {}
        out.append(", ".join(str(x) for x in (a.get("addressLocality"), a.get("addressRegion"),
                                              a.get("addressCountry")) if isinstance(x, str) and x)
                   or str(p.get("name") or ""))
    return " | ".join(filter(None, out))


def card_from(site, url, ld, page_text):
    """Turn a posting's JSON-LD (plus visible text for pay) into a search card."""
    org = ld.get("hiringOrganization") or {}
    parts = [strip_html(str(ld.get(k) or "")) for k in ("description", "responsibilities", "qualifications")]
    jd = "\n".join(p for p in parts if p)
    months = (ld.get("experienceRequirements") or {})
    months = months.get("monthsOfExperience") if isinstance(months, dict) else None
    if months and "year" not in jd.lower():
        jd += f"\nRequirements: {int(months) // 12}+ years of experience."
    allowed = json.dumps(ld.get("applicantLocationRequirements") or "")
    remote = ld.get("jobLocationType") == "TELECOMMUTE" and (allowed.strip('"') == "" or
                                                             bool(re.search(r"United States|USA?\b", allowed)))
    company = "Meta" if site == "meta" else str(org.get("name") or "")
    card = dict(source="Wellfound" if site == "wellfound" else "Meta Careers",
                ats="Wellfound" if site == "wellfound" else "Meta Careers", company=company, title=ld.get("title"),
                url=url, apply_url=url, location=_places(ld) or ("Remote" if remote else ""), remote=remote,
                posted=str(ld.get("datePosted") or "")[:10], job_type=str(ld.get("employmentType") or ""),
                job_id=url.rstrip("/").split("/")[-1].split("-")[0], jd=jd,
                closed=bool(re.search(r"no longer accepting|position (has been )?filled", page_text, re.I)))
    value = (ld.get("baseSalary") or {})
    value = value.get("value") if isinstance(value, dict) else None
    if isinstance(value, dict) and str(value.get("unitText", "YEAR")).upper().startswith("YEAR") and value.get("maxValue"):
        card["salary_min"], card["salary_max"] = value.get("minValue"), float(value["maxValue"])
    else:  # pay usually shown on the page even when the structured data omits it
        card["pay_text"] = " ".join(m.group(0) for m in
                                    re.finditer(r"(?:US)?\$\s?[\d,.]+\s?[Kk]?(?:\s*(?:-|–|to)\s*(?:US)?\$?\s?[\d,.]+\s?[Kk]?)?"
                                                r"(?:\s*(?:/|per )\s?(?:year|yr|hour|hr))?", page_text)).replace("US$", "$")[:400]
    return card


async def _run(ctx, tabs, headed):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not headed)
        context = await browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
        await context.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font")
                            else r.continue_())
        slots = asyncio.Semaphore(max(1, tabs))  # total open tabs
        per_site = {"wellfound": asyncio.Semaphore(3), "meta": asyncio.Semaphore(4)}  # stay under rate limits
        dead, stats = set(), ctx.http.stats

        def count(site, key):
            host = {"wellfound": "wellfound.com", "meta": "www.metacareers.com"}[site]
            stats.setdefault(host, {}).setdefault(key, 0)
            stats[host][key] += 1

        async def visit(site, url, ready):
            """Open url in its own tab, hand the loaded page to ready(page), close the tab."""
            async with per_site[site], slots:
                if site == "wellfound":
                    await asyncio.sleep(0.8)
                if ctx.stop.is_set() or site in dead:
                    return None
                page = await context.new_page()
                try:
                    r = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    if (r and r.status in (403, 429)) or CHALLENGE.search(await page.title()):
                        count(site, f"blocked{r.status if r else ''}")
                        dead.add(site)
                        ctx.http.dead.add(site)
                        return None
                    out = await ready(page)
                    count(site, "ok")
                    return out
                except Exception:
                    count(site, "error")
                    return None
                finally:
                    await page.close()

        async def posting(site, url, title):
            async def read(page):
                try:
                    await page.wait_for_function(
                        "() => [...document.querySelectorAll('script[type=\"application/ld+json\"]')]"
                        ".some(s => s.textContent.includes('JobPosting'))", timeout=9000)
                except Exception:
                    return None
                raw = await page.evaluate(
                    "() => [...document.querySelectorAll('script[type=\"application/ld+json\"]')]"
                    ".map(s => s.textContent).find(t => t.includes('JobPosting'))")
                text = await page.evaluate("() => (document.querySelector('main') || document.body).innerText")
                return json.loads(raw), text
            got = await visit(site, url, read)
            if not got:
                return
            card = card_from(site, url, *got)
            if card["company"] and card["title"] and ctx.wants(card):
                ctx.submit(card)

        async def listing(site, url, link_rx):
            async def read(page):
                try:
                    await page.wait_for_function(
                        "rx => [...document.querySelectorAll('a[href]')].some(a => new RegExp(rx).test(a.href))",
                        arg=link_rx, timeout=12000)
                except Exception:
                    return []
                return await page.evaluate(
                    "rx => [...document.querySelectorAll('a[href]')].filter(a => new RegExp(rx).test(a.href))"
                    ".map(a => [a.href.split('?')[0], (a.innerText || '').split('\\n')[0].trim()])", link_rx)
            found = await visit(site, url, read) or []
            todo = []
            for href, title in found:
                if not ctx.first_time(href):
                    continue
                # skip obvious non-target titles before spending a tab on the posting
                if title and len(title) > 8 and title_reason(title):
                    ctx.drops["title"] += 1
                    continue
                todo.append(posting(site, href, title))
            await asyncio.gather(*todo)

        await asyncio.gather(*(listing(*x) for x in listing_pages()))
        await browser.close()


def harvest(ctx, tabs=8, headed=True):
    try:
        import playwright  # noqa: F401
    except ImportError:
        ctx.error("browser tabs skipped: pip install playwright && python -m playwright install chromium")
        return
    asyncio.run(_run(ctx, tabs, headed))
