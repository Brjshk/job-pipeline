#!/usr/bin/env python
"""Link between the email agent and /full-job-search-and-apply (inbox watch after the apply stage).

  pipeline_link.py queries [days]              Gmail queries to run (JSON), noise senders already excluded
  pipeline_link.py triage <items.json> [out]   classify, match to a tracked application, pick a lane
  pipeline_link.py record <triaged.json>       store the outcomes (data/application_outcomes.json); prints the table
  pipeline_link.py status                      companies with an interview, test or offer in progress

items.json: [{id, threadId, from, subject, snippet | body, internalDate, last_from_me, has_draft}]
Lanes: DRAFT_REPLY  a person is waiting and can be answered by mail
       NEEDS_YOU    offer, test, booking link or cancelled call: only the user can act
       FETCH_BODY   the snippet stops before the verdict: get_thread, add "body", triage again
       PITCH        recruiter mail with no tracked application: belongs to /inbox-opportunity-agent
       FLAG         suspicious, never answered
       LOG          nothing to do
Read-only towards Gmail and the trackers.
"""
import glob
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import categorize  # noqa: E402
import outcomes as O  # noqa: E402
import rules as R  # noqa: E402

STORE = R.AGENT_DIR / "data" / "application_outcomes.json"
SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|company|co|group|technologies|pbc|plc|careers|talent|hiring|team)\b\.?", re.I)
STOP = set("senior staff principal lead sr the and for with remote hybrid engineer scientist us of in at to a".split())


def cfg():
    return R.load_config().get("pipeline", {})


def queries(days=None):
    c = cfg()
    noise = " OR ".join(c.get("noise_senders", []))
    base = f"in:inbox newer_than:{days or c.get('days', 3)}d -category:promotions -category:social" + (f" -from:({noise})" if noise else "")
    return {
        "people": f"{base} category:primary",
        "verdicts": f'{base} (interview OR availability OR assessment OR reschedule OR "next steps" OR "offer letter" OR "your offer")',
        "rejections": f'{base} ("move forward" OR "moving forward" OR "not selected" OR "other candidates" OR "no longer available" OR unfortunately OR regret)',
    }


def norm(s):
    s = re.sub(r"\(.*?\)", " ", s or "")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", SUFFIX.sub(" ", s).lower()).split())


def words(s):
    return {w for w in re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split() if len(w) > 1 and w not in STOP}


def load_applications(pattern=None):
    from openpyxl import load_workbook
    apps = []
    for f in sorted(glob.glob(pattern or cfg().get("trackers") or str(Path(R.W.OUTPUT) / "*" / "applications_*.xlsx"))):
        try:
            wb = load_workbook(f, read_only=True)
        except Exception as e:  # open in Excel or damaged: keep going with the others, but say so
            print(f"warning: skipped {Path(f).name}: {e}", file=sys.stderr)
            continue
        ws = next((wb[n] for n in ("All Applications", "Application Tracker") if n in wb.sheetnames), None)
        if ws is None:
            continue
        rows = ws.iter_rows(values_only=True)
        head = [str(h or "").strip() for h in next(rows, [])]
        for row in rows:
            d = dict(zip(head, row))
            if d.get("Company") and str(d.get("Status") or "").startswith(("Submitted", "Submission Unverified", "AlreadyApplied", "Already Applied")):
                apps.append({"company": str(d["Company"]), "role": str(d.get("Position") or ""), "date": str(d.get("Date") or "")[:10],
                             "ats": ats(d), "url": str(d.get("Job URL") or "")})
        wb.close()
    return apps


def ats(d):
    v = d.get("ATS Score") or d.get("ATS") or ""
    m = re.search(r"ATS\s*(\d+)\s*%", str(d.get("Fit Score") or ""))
    return f"{v}".rstrip("%") + "%" if str(v).rstrip("%").isdigit() else (m.group(1) + "%" if m else "not recorded")


def match(item, apps):
    """-> (application or None, how sure). Company must be named by the sender or the text; role picks among several."""
    name, email = item.get("sender_name", ""), item.get("sender_email", "")
    local, _, domain = email.partition("@")
    body = O.clean(item.get("body") or item.get("snippet") or "")
    hay = f" {norm(name)} {norm(item.get('subject'))} {norm(body)} "
    compact = {re.sub(r"[^a-z0-9]", "", x.lower()) for x in (local, *domain.split(".")[:-1])}
    sender_hits, text_hits = [], []
    for a in apps:
        c = norm(a["company"])
        if len(c) < 3:
            continue
        if c.replace(" ", "") in compact or f" {c} " in f" {norm(name)} ":
            sender_hits.append(a)
        elif f" {c} " in hay:
            text_hits.append(a)
    hits = sender_hits or text_hits
    if not hits:
        return None, "none"
    text = words(f"{item.get('subject')} {body}")
    raw = f"{item.get('subject')} {body}"

    def score(a):
        ids = re.findall(r"[A-Z]{0,3}-?\d{5,}", a["url"])
        want = words(a["role"])
        return (any(i in raw for i in ids), len(want & text) / len(want) if want else 0, a["date"])
    best = max(hits, key=score)
    ids, overlap, _ = score(best)
    roles = {norm(a["role"]) for a in hits}
    if ids or overlap >= 0.6:
        return best, "company+role"
    if len(roles) == 1 and sender_hits:
        return best, "company"
    return {**best, "role": f"one of {len(roles)} roles", "ats": "not recorded", "url": ""}, "company only"


def lane(it):
    oc = it["outcome"]
    if it["tone_group"] == "SUSPICIOUS":
        return "FLAG"
    if oc == "NEEDS_BODY":
        return "FETCH_BODY"
    if it.get("last_from_me") or oc in ("REJECTION", "CONFIRMATION", "SCHEDULED"):
        return "LOG"
    if oc in ("OFFER", "ASSESSMENT"):
        return "NEEDS_YOU"
    can_reply = O.is_human(it["sender_email"], it["domain_type"])
    if oc == "INTERVIEW":
        if it.get("has_draft") or it["outcome_match"] == "cancelled" or not can_reply:
            return "NEEDS_YOU"
        return "DRAFT_REPLY"
    text = O.clean(it.get("body") or it.get("snippet") or "")
    if len(text) < 120 and "?" not in text and not O.hit(O.ASKS + [r"let me know", r"please"], text):
        return "LOG"  # "Great, have a nice weekend!"
    if can_reply and it["tone_group"] == "PROFESSIONAL":
        if it["application"]:
            return "NEEDS_YOU" if it.get("has_draft") else "DRAFT_REPLY"
        return "PITCH" if it["category"] in ("HR/Recruiter", "Hiring Manager") else "LOG"
    return "LOG"


def triage(items, apps=None):
    apps = load_applications() if apps is None else apps
    out = []
    for raw in items:
        it = categorize.classify_one(dict(raw))
        if it["tone_group"] == R.SUSPICIOUS:
            it["outcome"] = "NONE"
        relevant = it["outcome"] != "NONE" or O.is_human(it["sender_email"], it["domain_type"])
        it["application"], it["match"] = match(it, apps) if relevant else (None, "none")
        it["lane"] = lane(it)
        out.append(it)
    return out


def load_store():
    return json.loads(STORE.read_text(encoding="utf-8")) if STORE.exists() else {}


def record(items):
    store, new = load_store(), []
    for it in items:
        if it["lane"] == "FETCH_BODY" or it["outcome"] == "NONE" or it.get("last_from_me"):  # our own mail is not an employer's answer
            continue
        a = it.get("application") or {}
        ms = it.get("internalDate")
        rec = {"company": a.get("company") or it["sender_name"] or it["sender_email"], "role": a.get("role", ""), "ats": a.get("ats", "not recorded"),
               "applied": a.get("date", ""), "url": a.get("url", ""), "match": it["match"], "outcome": it["outcome"], "lane": it["lane"],
               "subject": it.get("subject", ""), "thread": it.get("threadId", ""),
               "at": datetime.fromtimestamp(int(ms) / 1000).isoformat(timespec="minutes") if ms else ""}
        if it["id"] not in store:
            new.append(rec)
        store[it["id"]] = rec
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STORE)
    return new


def active(store):
    """Latest state per company+role; a later rejection closes it."""
    last = {}
    for r in sorted(store.values(), key=lambda r: r["at"]):
        if r["outcome"] != "CONFIRMATION":
            last[(norm(r["company"]), norm(r["role"]))] = r
    return [r for r in last.values() if r["outcome"] in ("INTERVIEW", "SCHEDULED", "ASSESSMENT", "OFFER")]


def table(recs):
    lines = ["| Company | Role | ATS | Outcome | Next |", "|---|---|---|---|---|"]
    order = ["OFFER", "INTERVIEW", "ASSESSMENT", "SCHEDULED", "REJECTION", "CONFIRMATION"]
    cell = lambda s: str(s).replace("|", "/")  # noqa: E731
    for r in sorted(recs, key=lambda r: order.index(r["outcome"])):
        lines.append(f"| {cell(r['company'])} | {cell(r['role']) or 'no tracked application'} | {r['ats']} | {r['outcome']} | {r['lane']} |")
    return "\n".join(lines)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    cmd, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if cmd == "queries":
        print(json.dumps(queries(*args[:1]), indent=1))
    elif cmd == "triage" and args:
        out = triage(R.read_json_arg(args[0]))
        if len(args) > 1:
            Path(args[1]).write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
        for it in out:
            print(f"{it['lane']:<12}{it['outcome']:<13}{it['id']}  {(it['application'] or {}).get('company') or it['sender_name'] or it['sender_email']} [{it['match']}] - {it.get('subject', '')[:70]}")
    elif cmd == "record" and args:
        new = record(R.read_json_arg(args[0]))
        if new:
            R.W.log('Inbox', '; '.join(f"{r['company']}: {r['outcome'].lower()}" for r in new if r['outcome'] != 'CONFIRMATION') or f'{len(new)} confirmations', replies=[[r['company'], r['role'], r['outcome'], r['lane']] for r in new if r['outcome'] != 'CONFIRMATION'])
        print(f"{len(new)} new outcomes\n{table(new)}" if new else "0 new outcomes")
    elif cmd == "status":
        print(table(active(load_store())))
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
