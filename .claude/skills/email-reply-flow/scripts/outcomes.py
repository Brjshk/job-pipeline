"""What a job email means for an application: deterministic, shared by categorize.py and pipeline_link.py.

outcome(sender_email, domain_type, subject, text, full_body) returns one of
  OFFER, INTERVIEW (they are waiting on us), SCHEDULED (already booked), ASSESSMENT, REJECTION, CONFIRMATION, NEEDS_BODY, NONE
NEEDS_BODY = a company/ATS mail about an application whose Gmail snippet is cut off before the verdict:
fetch the thread and classify again with "body" set.
"""
import html
import re

import rules as R

ROLE_LOCALS = re.compile(
    r"^(applyonline|no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|automated|robot|reply|feedback|consumer|hiring|careers?|jobs?|"
    r"jobalerts|jobseekers|newsletter|recruiting|talent|team|updates?|alerts?|info|hi|hello|help|support|news|marketing|hr|workday|globalhr)\b", re.I)

# Mail streams of automated systems: comcast@otp.workday.com, x@workflow.email.ocs.oraclecloud.com ...
MACHINE_SUBDOMAIN = re.compile(r"(^|\.)(otp|workflow|e?mail|alerts?|notify|notifications?|invites?|surveys?|updates?|bounce|eumail|services)\.[^@]*\.", re.I)

SURVEY = [r"\b(this|a|our|short|brief|quick) survey\b", r"(share|provide) (your )?feedback", r"anonymous feedback", r"help us improve", r"did you hear back"]
ALERT_BODY = [r"\bjobs? matching your\b", r"\byour job alerts?\b"]
DIGEST = [r"\bmore (new )?jobs?\b", r"new jobs? (similar|in|for|matching)", r"job alert", r"latest .{0,20}job matches"]
REJECTION = [
    r"(not|no longer|won'?t|unable to) (to )?(be )?(mov(e|ing)|proceed(ing)?|progress(ing)?|continu(e|ing)) (forward|ahead|with|further)",
    r"decided (not|against) (to )?(mov|proceed|continu|progress|pursu)",
    r"(mov(e|ing)|proceed(ing)?|progress(ing)?|continu(e|ing)) (forward |ahead )?with (other|another|different)\b",
    r"\b(were|are|was|been|have) not (been )?selected\b", r"pursue other (candidates|applicants)",
    r"no longer (available|accepting|open)", r"regret to inform",
    r"position (has been|was|is) (closed|filled|cancell?ed)", r"not the right (match|fit)",
    r"(don'?t|do not) think it'?s the right (match|fit)", r"whose (experience|background|skills?|qualifications?) (more|better)",
]
OFFER = [r"\boffer letter\b", r"\b(pleased|excited|happy|thrilled) to (extend|offer|make) (you )?(an |the )?(offer|position|role)?\b.{0,40}\b(offer|position|role)\b",
         r"\b(submitted|approved|prepar\w+|finali[sz]\w+|sent) your offer\b", r"\bnew hire orientation\b", r"\bextend(ing)? (you )?an offer\b"]
ASSESSMENT = [r"\b(codility|hackerrank|codesignal|coderpad|testgorilla|karat|hirevue)\b",
              r"(complete|take|invites? you to) .{0,30}\b(assessment|coding (test|challenge)|take[- ]home)\b"]
INTERVIEW = [r"\binterview\b", r"(share|submit|provide|send|confirm) (me |us )?your availab", r"phone screen", r"brief screening",
             r"invite you to (do|complete|schedule|a|an) .{0,30}(screen|call|chat|conversation)", r"\breschedul",
             r"schedule (a|your|an|our) .{0,20}(call|chat|meeting|conversation|screen)"]
CANCELLED = [r"^cancell?ed( event)?:", r"\binterview (has been |was )?cancell?ed"]
SCHEDULED = [r"^(updated )?invitation( from an unknown sender)?:", r"^accepted:", r"upcoming .{0,30}interview", r"interview .{0,60}\b(is|has been) confirmed",
             r"calendar invite for your", r"details for your .{0,30}interview", r"interview confirmation", r"has scheduled an interview", r"you are confirmed for"]
ASKS = [r"would you like to reschedule", r"(have|need) to reschedule", r"could you (please )?(share|send|provide|let)", r"share your availab"]
HUMAN_INTERVIEW = [r"\bnext steps?\b", r"love to (hear|learn|chat|talk|connect|speak)", r"are you (free|available)", r"time to (chat|talk|connect)"]
CONFIRMATION = [r"(received|have) your application", r"application .{0,140}(has been|was) (successfully )?(received|submitted|sent)", r"application is in\b", r"arrived safely",
                r"(is|are|will be|will) (currently )?review(ing)? (your|it|applications?)", r"first step towards a career"]
ABOUT_APPLICATION = [r"your application\b", r"thank(s| you) for (applying|your application|your interest in|considering|taking the time)",
                     r"application update", r"applying to"]
# "If you are not selected ..." / "if selected for an interview ..." is receipt boilerplate, not a verdict.
CONDITIONAL = re.compile(r"[^.!?\n]*\b(if|should you|in the event|whether or not|once)\b[^.!?\n]*[.!?\n]?", re.I)


def clean(text):
    t = html.unescape(text or "").replace("’", "'")
    t = re.sub(r"[͏​-‏﻿]", "", t)
    # drop quoted history so an old "interview" line cannot decide the newest message
    t = re.split(r"\s+On (?:\w{3},|.{5,30}\d{4}).{5,200}?wrote:|\n-{2,} ?Original Message|\n_{10,}", t, maxsplit=1, flags=re.S)[0]
    return re.sub(r"[ \t\r\n]+", " ", t)


def hit(patterns, text):
    return next((m.group(0) for p in patterns if (m := re.search(p, text, re.I))), None)


def is_human(email, domain_type):
    local, _, domain = (email or "").partition("@")
    return (domain_type in ("company", "free") and bool(local) and not ROLE_LOCALS.match(local)
            and not MACHINE_SUBDOMAIN.search(domain))


def outcome(email, domain_type, subject, text, full_body=False):
    """-> (outcome, matched words or None)"""
    subject, text = clean(subject), clean(text)
    both = f"{subject}. {text}"
    human = is_human(email, domain_type)
    if R.is_ad(both):
        return "NONE", None
    if hit(SURVEY, both) or (not human and (hit(DIGEST, subject) or hit(ALERT_BODY, text))):
        return "NONE", None
    if hit(CANCELLED, subject) or hit(CANCELLED[1:], text):
        return "INTERVIEW", "cancelled"
    reply = human and re.match(r"re:", subject.strip(), re.I)  # a person answering an old invite: read what they wrote
    if (hit(SCHEDULED, subject) and not reply) or hit(SCHEDULED, text):
        asks = hit(ASKS, text)
        return ("INTERVIEW", asks) if asks else ("SCHEDULED", "already booked")
    firm = CONDITIONAL.sub(" ", both)
    for name, pats, where in (("REJECTION", REJECTION, firm), ("OFFER", OFFER, firm), ("ASSESSMENT", ASSESSMENT, both),
                              ("INTERVIEW", INTERVIEW, both if human else firm)):
        m = hit(pats, where)
        if m:
            return name, m
    if human:
        m = hit(HUMAN_INTERVIEW, both)
        if m and hit(ABOUT_APPLICATION + [r"\brole\b", r"\bposition\b"], both):
            return "INTERVIEW", m
    m = hit(CONFIRMATION, both)
    if m:
        return "CONFIRMATION", m
    m = hit(ABOUT_APPLICATION, both)
    if m:
        return ("CONFIRMATION" if full_body else "NEEDS_BODY"), m
    return "NONE", None
