#!/usr/bin/env python
"""Run state + audit log for the email reply flow (Read Email dedupe, and the record step).

Keys are Gmail *message* ids (the latest message in a thread), so a new reply on an old
thread is picked up again while an already-handled message is skipped.

  reply_state.py new   <ids.json|->         print only the ids not yet handled (final status)
  reply_state.py mark  --id MSG --thread T --status S [--to E] [--category C] [--draft-id D] [--note N]
                       [--name N --company C --subject S --summary "what was sent" --next X --link URL]
                       [--sent-id ID]   id of the message we sent (Gmail reply result) so manual_sent.py
                                        can tell it apart from mail you or the team sent by hand
                       [--sent-by Automation|Me|Team]  default Automation for SENT
                       A SENT mark also rebuilds Sent_Mail_Tracker.xlsx (see sent_tracker.py).
  reply_state.py log-many <items.json|->    mark many no-reply mails at once: [{"id","thread","status","category"}]
                                            status LOGGED or BLOCKED only; pending/final items are left as they are
  reply_state.py show  [--pending]          print state (pending = DRAFTED / ASKED items)

Statuses: SENT, DISCARDED, LOGGED (no-reply mail), BLOCKED (suspicious) are final;
          DRAFTED, ASKED are pending and come back on the next run.
Every mark appends one JSON line to data/reply_log.jsonl.
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules import AGENT_DIR, read_json_arg  # noqa: E402

DATA = AGENT_DIR / "data"
STATE = DATA / "reply_state.json"
LOG = DATA / "reply_log.jsonl"
FINAL = {"SENT", "DISCARDED", "LOGGED", "BLOCKED"}
ALL = FINAL | {"DRAFTED", "ASKED"}


def load():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"messages": {}, "last_run": None}


def save(s):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2), encoding="utf-8")
    tmp.replace(STATE)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("src", nargs="?", default="-")
    m = sub.add_parser("mark")
    m.add_argument("--id", required=True)
    m.add_argument("--thread", default="")
    m.add_argument("--status", required=True, choices=sorted(ALL))
    for f in ("to", "category", "draft-id", "note", "verdict", "name", "company", "subject", "summary", "next", "link",
              "sent-id", "sent-by"):
        m.add_argument(f"--{f}", default="")
    lm = sub.add_parser("log-many")
    lm.add_argument("src")
    s = sub.add_parser("show")
    s.add_argument("--pending", action="store_true")
    a = ap.parse_args()
    st = load()

    if a.cmd == "new":
        ids = read_json_arg(a.src)
        fresh = [i for i in ids if st["messages"].get(i, {}).get("status") not in FINAL]
        print(json.dumps(fresh))
    elif a.cmd == "log-many":
        now = dt.datetime.now().isoformat(timespec="seconds")
        done, skipped = [], []
        for it in read_json_arg(a.src):
            i, status = it.get("id"), it.get("status", "LOGGED")
            if not i or status not in ("LOGGED", "BLOCKED") or i in st["messages"]:
                skipped.append(i)
                continue
            st["messages"][i] = rec = {"thread": it.get("thread", ""), "status": status, "category": it.get("category", ""), "at": now}
            done.append({"id": i, **rec})
        st["last_run"] = now
        save(st)
        DATA.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in done)
        print(json.dumps({"logged": len(done), "skipped": skipped}))
    elif a.cmd == "mark":
        now = dt.datetime.now().isoformat(timespec="seconds")
        rec = {"thread": a.thread, "status": a.status, "to": a.to, "category": a.category,
               "draft_id": a.draft_id, "verdict": a.verdict, "note": a.note, "at": now}
        for f in ("name", "company", "subject", "summary", "next", "link", "sent_id", "sent_by"):
            if getattr(a, f):
                rec[f] = getattr(a, f)
        if a.status == "SENT":
            rec.setdefault("sent_by", "Automation")
        st["messages"][a.id] = rec
        st["last_run"] = now
        save(st)
        DATA.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": a.id, **rec}) + "\n")
        out = {"marked": a.id, "status": a.status}
        if a.status == "SENT":
            try:
                import sent_tracker
                out["excel"] = sent_tracker.build()
            except Exception as e:  # never block the flow on the spreadsheet
                out["excel"] = {"status": "error", "error": str(e)}
        print(json.dumps(out))
    else:
        msgs = st["messages"]
        if a.pending:
            msgs = {k: v for k, v in msgs.items() if v["status"] not in FINAL}
        print(json.dumps({"last_run": st["last_run"], "messages": msgs}, indent=2))


if __name__ == "__main__":
    main()
