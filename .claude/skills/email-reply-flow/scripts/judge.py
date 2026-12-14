#!/usr/bin/env python
"""The Judge step: "Is the reply right and clear?"

Combines the deterministic tone guard (tone_guard.py) with Claude's self-review of the draft,
and returns the next edge of the flow diagram:

  WRONG            -> REGENERATE    (back to "Claude Writes Reply", with the reasons as feedback)
  NOT_CLEAR        -> ASK_APPROVAL  ("Ask You to Approve": Approve / Edit / Reject)
  RIGHT_AND_CLEAR  -> SEND          (only if the auto-send gate in config.json allows it, else ASK_APPROVAL)
  BLOCKED          -> DISCARD       (suspicious / no-reply: never sent, just logged)

Input: the tone_guard packet plus
  "attempt": 1,                          # how many times this reply has been written
  "category_uncertain": false,           # from categorize.py
  "known_contact": true,                 # contact already in memory
  "mode": "interactive" | "scheduled" | "pipeline",  # pipeline = called by full-job-search-and-apply
  "review": {                            # Claude's honest self-review of the draft
    "answers_question": true,            # replies to everything the sender asked
    "facts_grounded": true,              # every fact comes from the email, memory, profile or calendar
    "clear": true,                       # short, unambiguous, one clear next step
    "issues": ["..."]
  }
Output: {"verdict", "next_action", "reasons", "feedback", "guard"}.  Exit code: 0 for SEND, else 2.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rules as R  # noqa: E402
from tone_guard import check as guard_check  # noqa: E402

DEFAULTS = {
    "judge": {"max_rewrites": 2},
    "auto_send": {
        "enabled": False,
        "interactive_only": True,
        "require_known_contact": True,
        "allow_attachments": False,
        "categories": ["Interview", "HR/Recruiter", "Hiring Manager", "Colleague", "Business", "Friend", "Family", "Personal"],
    },
    "pipeline": {"auto_send": False},
}


def settings():
    cfg = R.load_config()
    out = {k: dict(v) for k, v in DEFAULTS.items()}
    for k in out:
        out[k].update(cfg.get(k, {}))
    return out


def judge(p, cfg=None):
    cfg = cfg or settings()
    g = guard_check(p)
    review = p.get("review") or {}
    attempt = int(p.get("attempt", 1))
    max_rewrites = int(cfg["judge"]["max_rewrites"])
    res = {"id": p.get("id"), "guard": g, "attempt": attempt}

    hard = [f for f in g["failures"] if f["kind"] == "hard"]
    if hard:
        return {**res, "verdict": "BLOCKED", "next_action": "DISCARD", "reasons": [f["detail"] for f in hard], "feedback": ""}

    # ---- Wrong: something Claude can fix by rewriting -------------------
    wrong = [f"{f['code']}: {f['detail']}" for f in g["failures"] if f["kind"] == "fix"]
    if review and review.get("facts_grounded") is False:
        wrong.append("FACTS: draft states something not in the email, memory, profile or calendar; use [PLACEHOLDER] instead")
    if review and review.get("answers_question") is False:
        wrong.append("INCOMPLETE: draft does not answer everything the sender asked")
    if wrong:
        wrong += [f"review: {i}" for i in review.get("issues", []) if review.get("facts_grounded") is False or review.get("answers_question") is False]
        if attempt <= max_rewrites:
            return {**res, "verdict": "WRONG", "next_action": "REGENERATE", "reasons": wrong,
                    "feedback": "Rewrite the reply and fix: " + "; ".join(wrong)}
        return {**res, "verdict": "NOT_CLEAR", "next_action": "ASK_APPROVAL",
                "reasons": [f"still failing after {attempt} attempts"] + wrong, "feedback": ""}

    # ---- Not clear: needs a human ----------------------------------------
    unclear = [f"{f['code']}: {f['detail']}" for f in g["failures"] if f["kind"] == "user"]
    if not review:
        unclear.append("no self-review supplied")
    elif review.get("clear") is False:
        unclear.append("review: reply is not clear" + (f" ({'; '.join(review.get('issues', []))})" if review.get("issues") else ""))
    if p.get("category_uncertain"):
        unclear.append(f"category uncertain ({p.get('category')})")
    if unclear:
        return {**res, "verdict": "NOT_CLEAR", "next_action": "ASK_APPROVAL", "reasons": unclear, "feedback": ""}

    # ---- Right & clear: send, if the auto-send gate allows ---------------
    gate = cfg["auto_send"]
    held = []
    if not gate.get("enabled"):
        held.append("auto-send is off in config.json")
    if p.get("mode") == "pipeline" and not cfg.get("pipeline", {}).get("auto_send"):
        held.append("pipeline runs only draft (config.json > pipeline.auto_send is off)")
    if gate.get("interactive_only") and p.get("mode", "interactive") != "interactive":
        held.append("scheduled runs never send")
    if gate.get("require_known_contact") and not p.get("known_contact"):
        held.append("first reply to a new contact")
    if p.get("category") not in gate.get("categories", []):
        held.append(f"category {p.get('category')} is not in auto_send.categories")
    if p.get("attachments") and not gate.get("allow_attachments"):
        held.append("reply has attachments")
    if held:
        return {**res, "verdict": "RIGHT_AND_CLEAR", "next_action": "ASK_APPROVAL", "reasons": ["held for approval: " + "; ".join(held)], "feedback": ""}
    return {**res, "verdict": "RIGHT_AND_CLEAR", "next_action": "SEND", "reasons": [], "feedback": ""}


def main():
    data = R.read_json_arg(sys.argv[1] if len(sys.argv) > 1 else "-")
    packets = data if isinstance(data, list) else [data]
    cfg = settings()
    out = [judge(p, cfg) for p in packets]
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(out if isinstance(data, list) else out[0], indent=2, ensure_ascii=False))
    sys.exit(0 if all(o["next_action"] == "SEND" for o in out) else 2)


if __name__ == "__main__":
    main()
