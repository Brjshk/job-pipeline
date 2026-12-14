"""One-shot search prep: builds a compact seen-set + blocklist in a single call.

Usage:  python prep_search.py
Writes: data/seen_compact.json   (small; safe for the worker to Read)
Prints: a one-line summary.

Replaces the worker hand-writing Python each run to read past_jobs_seen.json
(the raw history), every tracker xlsx, every Resumes_* folder and the blocklist.
"""
import glob
import json
import os
import re
import sys
from datetime import date

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402
from rules import norm_company, norm_title, url_ids  # noqa: E402  (re-exported for older callers)

SKILL = W.DATA  # history and caches live in data/
TRACKER_DIRS = [os.path.join(W.OUTPUT, "*")]
TRACKER_GLOBS = ["applications_*.xlsx"]
RESUME_GLOB = os.path.join(W.OUTPUT, "*", "resumes", "*.pdf")

def blocklist_active(entry, today=None):
    """Honour mode "flag" (warn only) and expired ISO "until" dates; free-text "until" stays blocked."""
    if entry.get("mode") == "flag":
        return False
    m = re.match(r"(\d{4})-(\d\d)(?:-(\d\d))?$", str(entry.get("until") or "").strip())
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)) >= (today or date.today())
    return True


def main():
    pairs, ids = set(), set()

    # 1. past_jobs_seen.json
    past = os.path.join(SKILL, "past_jobs_seen.json")
    if os.path.exists(past):
        with open(past, encoding="utf-8") as f:
            history = json.load(f)
        for j in history:
            if j.get("job_id"):
                ids.add(str(j["job_id"]))
            ids.update(url_ids(j.get("url")))
            pairs.add(norm_company(j.get("company")) + "|" + norm_title(j.get("role") or j.get("title")))

    # 2. every tracker xlsx (Company + Position columns found by header name)
    n_trackers = 0
    for d in TRACKER_DIRS:
        for g in TRACKER_GLOBS:
            for path in glob.glob(os.path.join(d, g)):
                if os.path.basename(path).startswith("~$"):
                    continue
                try:
                    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                except Exception:
                    continue
                n_trackers += 1
                for ws in wb:
                    rows = ws.iter_rows(values_only=True)
                    header = next(rows, None)
                    if not header:
                        continue
                    h = [str(c or "").strip().lower() for c in header]
                    ci = next((i for i, x in enumerate(h) if x == "company"), None)
                    ti = next((i for i, x in enumerate(h) if x in ("position", "title", "role")), None)
                    ui = next((i for i, x in enumerate(h) if "url" in x or "link" in x), None)
                    if ci is None or ti is None:
                        continue
                    for r in rows:
                        if r[ci] and r[ti]:
                            pairs.add(norm_company(r[ci]) + "|" + norm_title(r[ti]))
                        if ui is not None and r[ui]:
                            ids.update(url_ids(str(r[ui])))

    # 3. resume filenames (Title_Company.pdf) -> company-level hints
    resume_names = sorted({os.path.splitext(os.path.basename(p))[0].lower() for p in glob.glob(RESUME_GLOB)})

    # 4. blocklist
    with open(W.BLOCKLIST, encoding="utf-8") as f:
        bl = json.load(f)
    blocked = set()
    for e in bl.get("exclude_companies", []):
        if isinstance(e, str):
            e = {"company": e}
        if not blocklist_active(e):
            continue
        for name in [e["company"]] + [x for x in e.get("aliases", []) if not x.endswith("(no)")]:
            for part in name.split("/"):
                blocked.add(norm_company(re.sub(r"\(.*?\)", "", part)))
    blocked.discard("")

    out = {
        "built": str(date.today()),
        "seen_ids": sorted(ids),
        "seen_pairs": sorted(pairs),
        "resume_names": resume_names,
        "blocked_companies": sorted(blocked),
        "flag_friction": bl.get("flag_friction", []),
        "hard_skip_patterns": bl.get("hard_skip_patterns", []),
    }
    with open(os.path.join(SKILL, "seen_compact.json"), "w", encoding="utf-8") as f:
        json.dump(out, f)
    print(f"seen_compact.json: {len(ids)} ids, {len(pairs)} company|title pairs, "
          f"{n_trackers} trackers, {len(resume_names)} resumes, {len(blocked)} blocked companies")


if __name__ == "__main__":
    main()
