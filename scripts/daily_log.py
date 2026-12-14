"""One short page per day: logs/<date>.md. The scripts add their own lines; agents add the rest.

  python scripts/daily_log.py add "<Stage>" "<one line>"       what happened
  python scripts/daily_log.py problem "<Stage>" "<one line>"   something failed
  python scripts/daily_log.py need "<Company>: <what you must do> <link>"
  python scripts/daily_log.py done "<text of the need>"        clears matching needs
  python scripts/daily_log.py show [date]                      print the page

The page is rebuilt from data/events.jsonl and the day's application tracker, so never edit it by hand.
"""
import json
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import workspace as W  # noqa: E402

EVENTS = os.path.join(W.DATA, "events.jsonl")
MAX_APPS, MAX_LIST, MAX_STEPS = 60, 15, 15  # keeps a busy day readable in a couple of minutes


def add(stage, text, kind="step", day=None, **data):
    os.makedirs(W.DATA, exist_ok=True)
    day = str(day or date.today())
    e = {"day": day, "time": datetime.now().strftime("%H:%M"), "kind": kind, "stage": stage, "text": " ".join(str(text).split())[:300], **data}
    with open(EVENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return build(day)


def events(day):
    if not os.path.exists(EVENTS):
        return []
    with open(EVENTS, encoding="utf-8") as f:
        return [e for e in map(json.loads, filter(str.strip, f)) if e["day"] == day]


def applications(day):
    path = os.path.join(W.OUTPUT, day, f"applications_{day}.xlsx")
    if not os.path.exists(path):
        return []
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    rows = list(wb["All Applications"].iter_rows(values_only=True))
    wb.close()
    latest = {}  # a retried job has several rows: the last one is its current state
    for r in rows[1:]:
        d = dict(zip(rows[0], r))
        latest[(d.get("Company"), d.get("Position"))] = d
    return list(latest.values())


def cell(v):
    return str("" if v is None else v).replace("|", "/").replace("\n", " ")


def capped(lines, n, where):
    return lines[:n] + ([f"- ...and {len(lines) - n} more in `{where}`"] if len(lines) > n else [])


def build(day):
    ev, apps = events(day), applications(day)
    status = [str(a.get("Status") or "") for a in apps]
    sent = sum(s == "Submitted" for s in status)
    wait = [a for a, s in zip(apps, status) if s.startswith("Waiting")]
    cleared = [e["text"].lower() for e in ev if e["kind"] == "done"]
    needs = [f"- {cell(a.get('Company'))}, {cell(a.get('Position'))}: {cell(a.get('Notes'))[:200]} {cell(a.get('Job URL'))}" for a in wait]
    needs += [f"- {e['text']}" for e in ev if e["kind"] == "need"]
    needs = [n for n in dict.fromkeys(needs) if not any(c in n.lower() for c in cleared)]
    problems = list(dict.fromkeys(f"- {e['stage']}: {e['text']}" for e in ev if e["kind"] == "problem"))
    replies = [r for e in ev for r in e.get("replies", [])]
    total = lambda k: sum(e.get(k, 0) for e in ev)  # noqa: E731
    out = [f"# {date.fromisoformat(day):%A, %d %B %Y}", "",
           "| Jobs found | Resumes made | Submitted | Need you | Other outcomes |", "|---|---|---|---|---|",
           f"| {total('found')} | {total('resumes')} | **{sent}** | **{len(needs)}** | {len(apps) - sent - len(wait)} |", ""]
    tracker = f"output/{day}/applications_{day}.xlsx"
    for title, lines in (("Needs you", capped(needs, MAX_LIST, tracker)), ("Problems", capped(problems, MAX_LIST, "data/events.jsonl"))):
        if lines:
            out += [f"## {title}", *lines, ""]
    if replies:
        out += ["## Employer replies", "| Company | Role | Reply | Next |", "|---|---|---|---|"]
        out += ["| " + " | ".join(map(cell, r)) + " |" for r in replies[-MAX_LIST:]] + [""]
    if apps:
        out += ["## Applications", "| Company | Role | ATS score | Status |", "|---|---|---|---|"]
        out += [f"| {cell(a.get('Company'))} | {cell(a.get('Position'))} | {cell(a.get('ATS Score')) or '-'} | {cell(a.get('Status'))} |" for a in apps[:MAX_APPS]]
        out += ([f"\n{len(apps) - MAX_APPS} more in `{tracker}`"] if len(apps) > MAX_APPS else []) + [""]
    steps = [e for e in ev if e["kind"] in ("step", "problem")]
    if steps:
        out += ["## What ran", *[f"- {e['time']} {e['stage']}: {e['text']}" for e in steps[-MAX_STEPS:]], ""]
    out += [f"Files: `output/{day}/`"]
    os.makedirs(W.LOGS, exist_ok=True)
    path = os.path.join(W.LOGS, day + ".md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return path


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    if len(a) == 3 and a[0] in ("add", "problem"):
        print(add(a[1], a[2], "step" if a[0] == "add" else "problem"))
    elif len(a) == 2 and a[0] in ("need", "done"):
        print(add("You", a[1], a[0]))
    elif a and a[0] == "show":
        with open(build(a[1] if len(a) > 1 else str(date.today())), encoding="utf-8") as f:
            print(f.read())
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
