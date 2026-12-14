#!/usr/bin/env python
"""Newest mail each person sent us (for the "Last mail from them" column of Sent_Mail_Tracker.xlsx).

  inbox_log.py ingest <messages.json|->   record incoming messages; keeps only the newest per sender
  inbox_log.py show                       print the store

messages.json: a JSON list of incoming messages (Gmail inbox, or LinkedIn threads):
  {"from": "a@b.com" | "<thread id>@linkedin.message", "name": "...", "subject": "...",
   "snippet": "<first ~200 chars of what they wrote>", "message_id": "...", "thread_id": "...",
   "date": "<ISO 8601 / RFC 2822>" or "internal_date": <epoch ms>, "channel": "Email" | "LinkedIn",
   "link": "<thread url>"}
Store: data/last_incoming.json  {sender address: newest message}. Then the tracker is rebuilt.
"""
import datetime as dt
import email.utils
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules import AGENT_DIR, read_json_arg  # noqa: E402

STORE = AGENT_DIR / "data" / "last_incoming.json"
LOG = AGENT_DIR / "data" / "reply_log.jsonl"


def addr(s):
    s = (s or "").strip()
    return (email.utils.parseaddr(s)[1] or s).lower()


def undot(a):
    local, _, dom = (a or "").lower().partition("@")
    return local.replace(".", "") + "@" + dom


def clean(text):
    """Unescape HTML entities and drop the quoted older mail ('On Mon, ... wrote: ...')."""
    t = " ".join(html.unescape(text or "").split())
    return re.split(r"\s+On \w{3},? .{5,160}?wrote:", t, maxsplit=1)[0].strip()


def local_time(value):
    """Any date form -> naive local datetime (same clock as the reply log)."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) or str(value).isdigit():
        return dt.datetime.fromtimestamp(int(value) / 1000)
    s = str(value).strip()
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = email.utils.parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def gmail_id_time(mid):
    """Gmail message ids carry their timestamp: int(id, 16) >> 20 = epoch ms."""
    try:
        if re.fullmatch(r"[0-9a-f]{16}", mid or ""):
            return dt.datetime.fromtimestamp((int(mid, 16) >> 20) / 1000)
    except (ValueError, OSError):
        pass
    return None


def load():
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ingest(items):
    store, changed = load(), 0
    for it in items:
        a = addr(it.get("from"))
        if not a:
            continue
        when = local_time(it.get("internal_date") or it.get("date")) or gmail_id_time(it.get("message_id"))
        if when is None:
            continue
        rec = {"at": when.isoformat(timespec="seconds"), "name": it.get("name", ""),
               "subject": it.get("subject", ""), "snippet": clean(it.get("snippet"))[:240],
               "message_id": it.get("message_id", ""), "thread_id": it.get("thread_id", ""),
               "channel": it.get("channel") or ("LinkedIn" if a.endswith("@linkedin.message") else "Email"),
               "link": it.get("link", "")}
        old = store.get(a)
        if old is None or old.get("at", "") < rec["at"]:
            store[a] = rec
            changed += 1
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STORE)
    return changed


def from_log():
    """Fallback for senders not in the store: every log record's id is the incoming message
    we handled (Gmail id, or LinkedIn key 'li:<thread>:<time of their last message>')."""
    out = {}
    if not LOG.exists():
        return out
    for raw in LOG.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        a = addr(r.get("to"))
        if not a or r.get("sent_by", "Automation") != "Automation" or r.get("note") == "unlogged batch":
            continue
        rid = r.get("id", "")
        when = gmail_id_time(rid)
        m = re.match(r"li:[^:]+:(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2})?)", rid)
        if when is None and m:
            when = local_time(m.group(1))
        if when is None:
            continue
        asked = (r.get("summary") or "").split(";")[0].strip()
        rec = {"at": when.isoformat(timespec="seconds"), "subject": r.get("subject", ""), "snippet": asked,
               "channel": "LinkedIn" if a.endswith("@linkedin.message") else "Email", "from_log": True}
        if a not in out or out[a]["at"] < rec["at"]:
            out[a] = rec
    return out


def newest_for(addresses, store=None, log_fallback=None):
    """Newest incoming message from any of a contact's addresses (dot-insensitive)."""
    store = load() if store is None else store
    log_fallback = from_log() if log_fallback is None else log_fallback
    keys = {undot(addr(a)) for a in addresses if a}

    def newest(src):
        hits = [rec for a, rec in src.items() if undot(a) in keys]
        return max(hits, key=lambda r: r["at"]) if hits else None

    real, logged = newest(store), newest(log_fallback)
    if real is None:
        return logged
    if logged is None:
        return real
    # the log's time comes from the Gmail id (a few seconds off) and has no real text:
    # it only wins when it is clearly a newer message than the one in the store
    gap = (dt.datetime.fromisoformat(logged["at"]) - dt.datetime.fromisoformat(real["at"])).total_seconds()
    return logged if gap > 600 else real


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "ingest":
        n = ingest(read_json_arg(sys.argv[2] if len(sys.argv) > 2 else "-"))
        out = {"updated": n, "store": str(STORE)}
        try:
            import sent_tracker
            out["excel"] = sent_tracker.build()
        except Exception as e:  # never block the flow on the spreadsheet
            out["excel"] = {"status": "error", "error": str(e)}
        print(json.dumps(out))
    elif len(sys.argv) >= 2 and sys.argv[1] == "show":
        print(json.dumps(load(), indent=1, ensure_ascii=False))
    else:
        print(__doc__)
        sys.exit(2)
