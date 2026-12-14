"""Deterministic shortlist filter for raw job cards.

Usage:  python filter_cards.py <cards.json> [out.json] [--max-age-days 7] [--min-salary 180000]

<cards.json>: list of {id, title, company, location, posted, url, source}
  posted = ISO date, or LinkedIn-style text ("2 days ago", "5 hours ago"), or "".
Reads seen_compact.json (run prep_search.py first). Drops: blocked companies,
already-seen ids/company+title pairs, non-target titles, junior/intern titles,
stale postings, NON-ELIGIBLE LOCATIONS (not US-remote / Bay Area / San Jose area),
and known salary_max below --min-salary (cards may carry salary_max). Prints drop counts and writes the shortlist (sorted newest first).
For a full crawl use search.py; this filter is for cards gathered by hand (e.g. a browser-only career page).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from prep_search import SKILL  # noqa: E402
from rules import Seen, age_days, location_ok, pair_key, title_reason  # noqa: E402


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    max_age = 7
    min_salary = 180000
    if "--max-age-days" in sys.argv:
        max_age = int(sys.argv[sys.argv.index("--max-age-days") + 1])
        args = [a for a in args if a != str(max_age)]
    if "--min-salary" in sys.argv:
        min_salary = int(sys.argv[sys.argv.index("--min-salary") + 1])
        args = [a for a in args if a != str(min_salary)]
    cards = json.load(open(args[0], encoding="utf-8"))
    seen = json.load(open(os.path.join(SKILL, "seen_compact.json"), encoding="utf-8"))
    known = Seen(seen)

    drops = {"dup_in_batch": 0, "blocked": 0, "seen_id": 0, "seen_pair": 0, "seen_resume": 0,
             "title": 0, "excluded_title": 0, "stale": 0, "location": 0, "salary_low": 0}
    keep, batch = [], set()
    for c in cards:
        cid = str(c.get("id") or "")
        title = c.get("title") or ""
        key = pair_key(c.get("company"), title)
        if (cid and cid in batch) or key in batch:
            drops["dup_in_batch"] += 1; continue
        batch.add(cid); batch.add(key)
        why = known.check(c.get("company"), title, c.get("url"), cid) or title_reason(title)
        if why:
            drops[why] += 1; continue
        if not location_ok(c.get("location")) and c.get("location"):
            drops["location"] += 1; continue
        sal = c.get("salary_max")
        if isinstance(sal, (int, float)) and 0 < sal < min_salary:
            drops["salary_low"] += 1; continue
        a = age_days(c.get("posted"))
        if a is not None and a > max_age:
            drops["stale"] += 1; continue
        c["age_days"] = a
        keep.append(c)

    keep.sort(key=lambda c: (c["age_days"] is None, c["age_days"] or 0))
    out = args[1] if len(args) > 1 else os.path.splitext(args[0])[0] + "_shortlist.json"
    json.dump(keep, open(out, "w", encoding="utf-8"), indent=1)
    print(f"in={len(cards)} kept={len(keep)} drops={drops} -> {out}")


if __name__ == "__main__":
    main()
