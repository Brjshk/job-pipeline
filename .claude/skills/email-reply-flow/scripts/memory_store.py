#!/usr/bin/env python
"""Per-contact memory for the email reply flow (steps: Pick Tone -> memory read, Update Memory -> write).

One file per person in memory/contacts/<slug>.md, plus memory/contacts/INDEX.md.
Matched by email address first, then exact name. Updated in place, never duplicated.

Commands
  migrate                          import legacy memory/contacts.md (idempotent; legacy file is kept)
  get    --email E [--name N]      print the contact as JSON ({} if unknown)
  note   --email E --who W --what X --next Y [--name N] [--company C] [--category CAT]
                                   append a short dated note (who, what, next step); creates the contact if new
  set-category --email E --category CAT [--confirmed]
                                   recategorize (used by the approval step's "Recategorize" action)
  list                             print all contacts as JSON
Every write re-reads the file and prints "saved" only when the change is really on disk.
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules import AGENT_DIR, CATEGORY_GROUP  # noqa: E402

MEM_DIR = AGENT_DIR / "memory"
CONTACTS_DIR = MEM_DIR / "contacts"
LEGACY = MEM_DIR / "contacts.md"
INDEX = CONTACTS_DIR / "INDEX.md"
FIELDS = ["name", "emails", "company", "category", "tone_group", "category_confirmed", "next_step", "updated"]


def today():
    return dt.date.today().isoformat()


def slugify(text):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:60] or "contact"


# ---------------------------------------------------------------- file format
def parse(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    meta, body = {}, text
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        body = m.group(2)
    meta["emails"] = [e.strip().lower() for e in meta.get("emails", "").split(",") if e.strip()]
    meta["category_confirmed"] = str(meta.get("category_confirmed", "false")).lower() == "true"
    notes = re.search(r"## Notes\n(.*?)(?=\n## |\Z)", body, re.S)
    log = re.search(r"## Log\n(.*?)(?=\n## |\Z)", body, re.S)
    meta["notes"] = [l[2:] for l in (notes.group(1) if notes else "").splitlines() if l.startswith("- ")]
    meta["log"] = [l[2:] for l in (log.group(1) if log else "").splitlines() if l.startswith("- ")]
    meta["file"] = str(path)
    return meta


def render(c):
    head = []
    for k in FIELDS:
        v = c.get(k, "")
        if k == "emails":
            v = ", ".join(c.get("emails", []))
        elif k == "category_confirmed":
            v = "true" if c.get(k) else "false"
        head.append(f"{k}: {v}")
    out = "---\n" + "\n".join(head) + "\n---\n\n## Notes\n"
    out += "".join(f"- {n}\n" for n in c.get("notes", []))
    out += "\n## Log\n" + "".join(f"- {n}\n" for n in c.get("log", []))
    return out


def all_contacts():
    if not CONTACTS_DIR.exists():
        return []
    return [parse(p) for p in sorted(CONTACTS_DIR.glob("*.md")) if p.name != "INDEX.md"]


def find(email=None, name=None):
    email = (email or "").lower().strip()
    contacts = all_contacts()
    if email:
        for c in contacts:
            if email in c["emails"]:
                return c
    if name:
        for c in contacts:
            if c.get("name", "").lower() == name.lower().strip():
                return c
    return None


def write(c):
    CONTACTS_DIR.mkdir(parents=True, exist_ok=True)
    path = Path(c["file"]) if c.get("file") else CONTACTS_DIR / f"{slugify(c.get('name') or c['emails'][0].split('@')[0])}.md"
    if not c.get("file"):
        base, i = path.stem, 2
        while path.exists():  # different person with the same name slug
            path = CONTACTS_DIR / f"{base}-{i}.md"
            i += 1
    c["updated"] = today()
    path.write_text(render(c), encoding="utf-8")
    c["file"] = str(path)
    rebuild_index()
    back = parse(path)  # verify the write really landed
    ok = back.get("category") == c.get("category") and back["log"] == c.get("log", []) and back["emails"] == c["emails"]
    return ok, path


def rebuild_index():
    lines = ["# Contact memory index (one line per contact; generated, do not hand-edit)", ""]
    for c in all_contacts():
        conf = "" if c["category_confirmed"] else " (unconfirmed)"
        nxt = f" | next: {c['next_step']}" if c.get("next_step") else ""
        lines.append(f"- [{c.get('name') or c['emails'][0]}]({Path(c['file']).name}) | {c.get('category', '?')}{conf} | {', '.join(c['emails'])}{nxt}")
    INDEX.write_text("\n".join(lines) + "\n", encoding="utf-8")


def public(c):
    if not c:
        return {}
    return {k: v for k, v in c.items()}


# ---------------------------------------------------------------- migration
def migrate():
    if not LEGACY.exists():
        print(json.dumps({"migrated": 0, "reason": "no legacy contacts.md"}))
        return
    text = LEGACY.read_text(encoding="utf-8")
    created, skipped = [], []
    for block in re.split(r"\n(?=## )", text):
        if not block.startswith("## "):
            continue
        header, *lines = block.splitlines()
        header = header[3:].strip()
        emails = [e.lower() for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", header)]
        title = re.sub(r"\(.*?\)", "", header).strip()
        name, _, company = title.partition(" - ")
        name, company = name.strip(), company.strip()
        if not emails:
            skipped.append(header)
            continue
        if find(emails[0]):
            skipped.append(f"{header} (already migrated)")
            continue
        bullets = [l[2:].strip() for l in lines if l.startswith("- ")]
        category, confirmed, next_step = "Other", True, ""
        for b in bullets:
            if b.lower().startswith("category:"):
                val = b.split(":", 1)[1]
                for cat in sorted(CATEGORY_GROUP, key=len, reverse=True):
                    if cat.lower() in val.lower() or (cat == "Business" and "business" in val.lower()):
                        category = cat
                        break
                if re.search(r"assum|confirm\)|\?", val, re.I):
                    confirmed = False
            if b.lower().startswith("follow-up:"):
                next_step = b.split(":", 1)[1].strip()
        c = {
            "name": name, "emails": emails, "company": company, "category": category,
            "tone_group": CATEGORY_GROUP.get(category, "PROFESSIONAL"), "category_confirmed": confirmed,
            "next_step": next_step, "notes": bullets, "log": [f"{today()} | migrated from contacts.md"],
        }
        ok, path = write(c)
        created.append({"name": name, "file": path.name, "category": category, "confirmed": confirmed, "saved": ok})
    print(json.dumps({"migrated": len(created), "contacts": created, "skipped": skipped}, indent=2))


# ---------------------------------------------------------------- commands
def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sub.add_parser("list")
    g = sub.add_parser("get")
    g.add_argument("--email", default="")
    g.add_argument("--name", default="")
    n = sub.add_parser("note")
    for f in ("email", "who", "what", "next"):
        n.add_argument(f"--{f}", required=True)
    for f in ("name", "company", "category"):
        n.add_argument(f"--{f}", default="")
    s = sub.add_parser("set-category")
    s.add_argument("--email", required=True)
    s.add_argument("--category", required=True, choices=sorted(CATEGORY_GROUP))
    s.add_argument("--confirmed", action="store_true")
    a = ap.parse_args()

    if a.cmd == "migrate":
        return migrate()
    if a.cmd == "list":
        return print(json.dumps([public(c) for c in all_contacts()], indent=2))
    if a.cmd == "get":
        return print(json.dumps(public(find(a.email, a.name)), indent=2))

    email = a.email.lower().strip()
    c = find(email, getattr(a, "name", "") or None)
    if a.cmd == "note":
        if a.category and a.category not in CATEGORY_GROUP:
            sys.exit(f"unknown category {a.category!r}")
        if c is None:
            c = {"name": a.name, "emails": [email], "company": a.company, "category": a.category or "Other",
                 "tone_group": CATEGORY_GROUP.get(a.category or "Other"), "category_confirmed": False,
                 "notes": [], "log": []}
        elif email not in c["emails"]:
            c["emails"].append(email)  # same person, new address
        if a.company and not c.get("company"):
            c["company"] = a.company
        if a.category and not c.get("category_confirmed"):
            c["category"], c["tone_group"] = a.category, CATEGORY_GROUP[a.category]
        c["log"] = c.get("log", []) + [f"{today()} | {a.who} | {a.what} | next: {a.next}"]
        c["next_step"] = "" if a.next.strip().lower() in ("none", "-", "") else a.next
    else:  # set-category
        if c is None:
            sys.exit(f"no contact with email {email}; use `note` to create one")
        old = c.get("category")
        c["category"], c["tone_group"] = a.category, CATEGORY_GROUP[a.category]
        c["category_confirmed"] = a.confirmed or c.get("category_confirmed", False)
        c["log"] = c.get("log", []) + [f"{today()} | recategorized {old} -> {a.category}{' (confirmed)' if a.confirmed else ''}"]
    ok, path = write(c)
    out = {"status": "saved" if ok else "FAILED", "file": str(path), "category": c["category"]}
    try:
        import sent_tracker
        out["excel"] = sent_tracker.build()["status"]
    except Exception as e:  # never block the flow on the spreadsheet
        out["excel"] = f"error: {e}"
    print(json.dumps(out))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
