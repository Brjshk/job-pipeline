#!/usr/bin/env python
"""Excel tracker of every reply that was sent: to whom, when, what.

  sent_tracker.py build      rebuild Sent_Mail_Tracker.xlsx from data/reply_log.jsonl

The workbook is regenerated from the log each time (the log is the source of truth),
so it is always complete even if an earlier write failed because Excel had it open.

Sheets
  Sent         every sent reply, one row each (grows fast), incl. mail sent by hand (manual_sent.py)
  Company      never empty: known company, else "Personal (Friend)", the email-domain name,
               "Personal email", "LinkedIn contact" or "Not specified"
  Category     "Anonymous" while unclear (empty / Other / Unknown); once contact memory or a
               later send gives a clear category, every row for that person shows it
  Memory       one row per person: Name, Channel, Email / LinkedIn ID, Category, Short note (last talk);
               a new message only updates the note, a new row appears only for a new person
reply_state.py calls build() automatically after every SENT mark.
"""
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules import AGENT_DIR  # noqa: E402

LOG = AGENT_DIR / "data" / "reply_log.jsonl"
OUT = AGENT_DIR / "Sent_Mail_Tracker.xlsx"
HEADERS = ["#", "Date & Time", "Channel", "To (name)", "Address / thread", "Company", "Category",
           "What was sent", "Message id"]
WIDTHS = [5, 18, 10, 24, 34, 24, 15, 70, 22]
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "icloud.com",
             "me.com", "aol.com", "proton.me", "protonmail.com", "rediffmail.com"}
SUBDOMAINS = {"ext", "mail", "email", "talent", "jobs", "careers", "hr", "recruiting", "us", "corp"}
PERSONAL_CATS = {"Friend", "Family", "Personal"}
CATEGORY_LABELS = {"Interview": "Interviewer"}  # tracker display names for categorizer labels


def _contacts():
    try:
        import memory_store
        return memory_store.all_contacts()
    except Exception:
        return []


def _match_contact(to, contacts):
    to = (to or "").lower().strip()
    if not to:
        return None
    local = to.split("@", 1)[0]
    for c in contacts:
        if to in c.get("emails", []):
            return c
    for c in contacts:  # LinkedIn "<slug>@linkedin.message" -> contact file name
        if Path(c.get("file", "")).stem == local:
            return c
        if any(e.split("@", 1)[0] == local for e in c.get("emails", [])):
            return c
    return None


def _log_lines_on(contact, day):
    """Contact-memory log lines for a date: '2026-12-07 | who | what | next: x'."""
    out = []
    for line in (contact or {}).get("log", []):
        parts = [p.strip() for p in line.split("|")]
        if parts and parts[0] == day:
            what = parts[2] if len(parts) > 2 else ""
            nxt = parts[3][5:].strip() if len(parts) > 3 and parts[3].startswith("next:") else ""
            out.append((what, nxt))
    return out


def _sent_records():
    """Unique SENT log records, oldest first, as (record, contact, what_was_sent)."""
    if not LOG.exists():
        return []
    sent, seen = [], set()
    for raw in LOG.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if r.get("status") != "SENT" or r.get("id") in seen:
            continue
        seen.add(r["id"])
        sent.append(r)

    contacts = _contacts()
    used = {}  # (contact file, day) -> how many memory lines already used
    out = []
    for r in sorted(sent, key=lambda x: x.get("at", "")):
        c = _match_contact(r.get("to", ""), contacts)
        day = (r.get("at") or "")[:10]
        what = r.get("summary", "")
        if c and not what:
            lines = _log_lines_on(c, day)
            k = (c.get("file"), day)
            i = used.get(k, 0)
            if lines:
                what = lines[min(i, len(lines) - 1)][0]
                if not r.get("next"):
                    r = {**r, "next": lines[min(i, len(lines) - 1)][1]}
                used[k] = i + 1
        out.append((r, c, what or r.get("note", "")))
    return out


def _at(r):
    try:
        return dt.datetime.fromisoformat(r.get("at", ""))
    except ValueError:
        return r.get("at", "")


def _channel(r):
    return "LinkedIn" if r["id"].startswith("li:") or r.get("to", "").endswith("@linkedin.message") else "Email"


def _sent_by(r):
    """Old log lines predate the field; they were all sent by the automation."""
    return r.get("sent_by") or "Automation"


ANONYMOUS = "Anonymous"
UNCLEAR = {"", "other", "unknown", "anonymous", "unclear"}


def _clear(cat):
    cat = (cat or "").replace("(unconfirmed)", "").strip()
    return "" if cat.lower() in UNCLEAR else cat


def _key(r, c):
    """One key per person: contact memory file when matched, else the address."""
    return (c or {}).get("file") or (r.get("to") or r.get("thread") or r["id"]).lower()


def _category_map(records):
    """Best-known category per contact, applied to ALL of that contact's rows, so when a
    category becomes clear later every earlier row updates on the next rebuild.
    Order: confirmed in contact memory > newest clear category on a logged send >
    unconfirmed guess in contact memory > Anonymous (empty / Other / Unknown)."""
    best = {}
    for r, c, _ in sorted(records, key=lambda x: x[0].get("at", "")):  # newest wins
        cat = _clear(r.get("category"))
        if cat:
            best[_key(r, c)] = cat
    out = {}
    for r, c, _ in records:
        k = _key(r, c)
        mem = _clear((c or {}).get("category"))
        if mem and (c or {}).get("category_confirmed"):
            cat = mem
        else:
            cat = best.get(k) or mem or ANONYMOUS
        out[k] = CATEGORY_LABELS.get(cat, cat)
    return out


def _category(r, c, cats=None):
    if cats is not None:
        return cats.get(_key(r, c), ANONYMOUS)
    cat = _clear(r.get("category")) or _clear((c or {}).get("category")) or ANONYMOUS
    return CATEGORY_LABELS.get(cat, cat)


def _company_from_address(addr):
    addr = (addr or "").lower().strip()
    if addr.endswith("@linkedin.message"):
        return "LinkedIn contact"
    dom = addr.split("@", 1)[1] if "@" in addr else ""
    if not dom:
        return ""
    if dom in FREE_MAIL:
        return "Personal email"
    labels = [l for l in dom.split(".")[:-1] if l not in SUBDOMAINS]  # drop TLD and ext./talent. etc.
    return labels[-1].replace("-", " ").title() if labels else ""


def _company_map(records, cats):
    """Company per contact, never empty: the known company (newest send, else contact memory);
    otherwise a meaningful label: 'Personal (Friend)' etc. for personal contacts, the name from
    the email domain (raydar.xyz -> Raydar), 'Personal email' for Gmail-type addresses,
    'LinkedIn contact', or 'Not specified'."""
    known = {}
    for r, c, _ in sorted(records, key=lambda x: x[0].get("at", "")):
        if r.get("company"):
            known[_key(r, c)] = r["company"]
    spelled = {re.sub(r"[^a-z0-9]", "", n.lower()): n for n in
               list(known.values()) + [(c or {}).get("company", "") for _, c, _ in records] if n}
    out = {}
    for r, c, _ in records:
        k = _key(r, c)
        name = known.get(k) or (c or {}).get("company", "")
        if name.lower().startswith("unknown"):  # e.g. "Unknown (recruiter for client)"
            name = "Not disclosed" + name[len("unknown"):]
        if not name:
            cat = cats.get(k, "")
            if cat in PERSONAL_CATS:
                name = f"Personal ({cat})"
            else:
                name = _company_from_address(r.get("to")) or "Not specified"
                name = spelled.get(re.sub(r"[^a-z0-9]", "", name.lower()), name)  # Paypal -> PayPal
        out[k] = name
    return out


def _what(text):
    """Drop the '[Me] ' / '[Automation, unlogged batch] ' tag from hand-logged summaries."""
    return re.sub(r"^\[(?:Me|Team|Automation)[^\]]*\]\s*", "", text or "")


def sent_rows(records=None):
    records = records if records is not None else _sent_records()
    cats = _category_map(records)
    cos = _company_map(records, cats)
    rows = []
    for r, c, what in records:
        rows.append([len(rows) + 1, _at(r), _channel(r),
                     r.get("name") or (c or {}).get("name", "") or "", r.get("to", ""),
                     cos[_key(r, c)], _category(r, c, cats), _what(what), r["id"]])
    return rows


NOTE_MAX = 160


def _short(text, limit=NOTE_MAX):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _contact_id(addr):
    """Email address as is; for LinkedIn only the thread/profile id."""
    return addr[:-len("@linkedin.message")] if addr.endswith("@linkedin.message") else addr


def _last_talk(sent_r, sent_what, incoming):
    """Newest message in either direction, as 'YYYY-MM-DD Me|Them: text'."""
    sent_at = str(sent_r.get("at", ""))
    if incoming:
        in_at = str(incoming.get("at", ""))
        text = (incoming.get("snippet") or incoming.get("subject") or "").strip()
        # compare to the minute; a date-only stamp counts as newer only on a later day
        n = min(len(in_at), 16)
        if text.lower() not in ("", "linkedin", "linkedin message") and in_at[:n] > sent_at[:n]:
            return _short(f"{in_at[:10]} Them: {text}")
    mine = re.sub(r"^Re:.*?:\s+(?=(?:Hi|Hello|Hey|Dear|Thanks|Thank)\b)", "", _what(sent_what))
    return _short(f"{sent_at[:10]} Me: {mine}")


def _group_people(records):
    """Records per person, in first-contact order. One person can have several keys (each
    LinkedIn thread has its own id), so keys are merged when the full name matches and
    at least one side is a LinkedIn thread."""
    by_key = {}
    for r, c, what in records:
        by_key.setdefault(_key(r, c), []).append((r, c, what))
    groups, by_name = [], {}
    for items in by_key.values():
        name = next((r.get("name") for r, _, _ in reversed(items) if r.get("name")), "")
        name = " ".join((name or (items[-1][1] or {}).get("name", "")).lower().split())
        linkedin = any(_channel(r) == "LinkedIn" for r, _, _ in items)
        g = by_name.get(name) if " " in name else None
        if g and (linkedin or g["linkedin"]):
            g["items"] += items
            g["linkedin"] = g["linkedin"] or linkedin
        else:
            g = {"items": list(items), "linkedin": linkedin}
            groups.append(g)
            if " " in name:
                by_name[name] = g
    return [sorted(g["items"], key=lambda x: x[0].get("at", "")) for g in groups]


def memory_rows(records=None):
    """One row per person, so the sheet only grows when someone new appears.

    Rows are ordered by first contact and keep their place; later messages only change
    the short note (and add a channel / address if the person used a new one).
    """
    records = records if records is not None else _sent_records()
    cats = _category_map(records)
    try:
        import inbox_log
        in_store, in_log = inbox_log.load(), inbox_log.from_log()
    except Exception:
        inbox_log = None
    rows = []
    for items in _group_people(records):
        last_r, c, last_what = items[-1]
        c = c or next((x for _, x, _ in reversed(items) if x), None)
        name = next((r.get("name") for r, _, _ in reversed(items) if r.get("name")), "") or (c or {}).get("name", "")
        addresses = sorted({r.get("to", "") for r, _, _ in items if r.get("to")})
        incoming = inbox_log.newest_for(addresses + (c or {}).get("emails", []),
                                        in_store, in_log) if inbox_log else None
        if not name:  # never blank: fall back to the address
            name = _contact_id(addresses[0]).split("@")[0] if addresses else "Unknown"
        rows.append([name, ", ".join(sorted({_channel(r) for r, _, _ in items})),
                     ", ".join(_contact_id(a) for a in addresses),
                     _category(last_r, c, cats), _last_talk(last_r, last_what, incoming)])
    return rows


def memory_for(email, name=""):
    """This person's row of the Memory sheet as a dict, or None. Computed from the same data as
    the sheet, so it is current even while the workbook is open in Excel."""
    wanted = _contact_id((email or "").lower().strip())
    name = " ".join((name or "").lower().split())
    rows = memory_rows()
    row = next((x for x in rows if wanted and wanted in x[2].lower().split(", ")), None)
    if not row and " " in name:
        row = next((x for x in rows if x[0].lower() == name), None)
    return dict(zip(("name", "channel", "id", "category", "last_talk"), row)) if row else None


MEMORY_COLS = [("Name", 26), ("Channel", 16), ("Email / LinkedIn ID", 42), ("Category", 16),
               ("Short note (last talk)", 100)]


def build():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    records = _sent_records()
    rows = sent_rows(records)
    wb = Workbook()
    ws = wb.active
    ws.title = "Sent"
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    head = PatternFill("solid", fgColor="1F4E78")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head
        cell.alignment = Alignment(vertical="center")
    for i, w in enumerate(WIDTHS, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for r in ws.iter_rows(min_row=2):
        r[1].number_format = "yyyy-mm-dd hh:mm"
        r[7].alignment = Alignment(wrap_text=True, vertical="top")
        if r[6].value == ANONYMOUS:
            r[6].font = Font(italic=True, color="7F7F7F")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{max(1, len(rows) + 1)}"

    m = wb.create_sheet("Memory")
    m.append([h for h, _ in MEMORY_COLS])
    mem = memory_rows(records)
    for row in mem:
        m.append(row)
    for cell in m[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head
        cell.alignment = Alignment(vertical="center")
    for i, (_, w) in enumerate(MEMORY_COLS, 1):
        m.column_dimensions[get_column_letter(i)].width = w
    for r in m.iter_rows(min_row=2):
        for cell in r:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if r[3].value == ANONYMOUS:
            r[3].font = Font(italic=True, color="7F7F7F")
    m.freeze_panes = "B2"
    m.auto_filter.ref = f"A1:{get_column_letter(len(MEMORY_COLS))}{max(1, len(mem) + 1)}"

    try:
        wb.save(OUT)
    except PermissionError:
        return {"status": "locked", "file": str(OUT), "rows": len(rows), "memory": len(mem),
                "hint": "Close the workbook in Excel; it is rebuilt on the next send or build."}
    return {"status": "saved", "file": str(OUT), "rows": len(rows), "memory": len(mem)}


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "build":
        print(__doc__)
        sys.exit(2)
    print(json.dumps(build()))
