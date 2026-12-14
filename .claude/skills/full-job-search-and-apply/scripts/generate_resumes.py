#!/usr/bin/env python
"""Generate pipeline resumes: JD text -> headline / SUMMARY / TECHNICAL KNOWLEDGE -> tailored PDF.

Truthful by construction: the resume can only contain sentences and skills that are written in
resume_facts.json. The OpenAI model never writes resume text. It only
  1. lists the job's must-have requirement phrases (keywords), and
  2. picks which approved opener and sentences fit the job best, in what order.
This script assembles the text, fills the layout boxes, and computes the gaps itself: any keyword that is not
literally present in the assembled text is reported as a gap. tailor_resume.py then writes the PDF.

Input (--jobs): JSON list of {"company", "title", "jd", "url"?, "file"?}
Usage:
  python generate_resumes.py --jobs jobs_in.json --out output/<date>/resumes
      [--model gpt-4o] [--report report.json] [--overwrite] [--offline] [--min-coverage 90] [--keep-specs]
--offline  no API call: pick sentences by matching the job text (also used automatically if the API call fails)
--min-coverage  only marks a resume "below target" in the report; it never causes invented content

The OpenAI key is read from $OPENAI_API_KEY, else from .env in the project folder.
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402
BASE_PDF, FACTS = W.BASE_PDF, W.FACTS
TAILOR = os.path.join(HERE, "tailor_resume.py")
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import own_ats as A  # noqa: E402  (independent score)
import tailor_resume as T  # noqa: E402  (layout measurements: wrap, limits)

SYSTEM = """You select content for one candidate's resume. You never write resume text.
Given a job description and a catalogue of approved sentences (id: text), return ONLY a JSON object:
{"keywords": [10-18 of the job's must-have hard requirements as SHORT skill names (languages, tools, platforms,
              ML/AI domains, methods), each 1-3 words exactly as the posting writes them, e.g. "LangGraph", "AWS",
              "recommendation systems"; never sentences, soft skills or company names],
 "opener": "<one opener id>",
 "sentences": [4 to 8 sentence ids, most relevant to this job first]}
Use only ids from the catalogue."""


def load_key():
    W.load_env()
    return os.environ.get("OPENAI_API_KEY", "").strip()


def slug(title, company):
    s = re.sub(r"[(\[].*?[)\]]", " ", title + " " + company)
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:90]


def ask_model(client, model, job, facts):
    catalogue = "OPENERS:\n" + "\n".join(f"{k}: {v}" for k, v in facts["openers"].items()) + \
        "\n\nSENTENCES:\n" + "\n".join(f"{k}: {v['text']}" for k, v in facts["sentences"].items())
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"{catalogue}\n\nJOB TITLE: {job.get('title')}\nJOB DESCRIPTION:\n{job['jd']}\n"}]
    kw = dict(model=model, messages=msgs, response_format={"type": "json_object"})
    try:
        r = client.chat.completions.create(temperature=0.2, **kw)
    except Exception as ex:  # some models reject a non-default temperature
        if "temperature" not in str(ex):
            raise
        r = client.chat.completions.create(**kw)
    return json.loads(r.choices[0].message.content)


def rank_skills(facts, jd, keywords):
    """Every approved skill with a relevance score for this job (higher = named by the job)."""
    scored = {}
    kw_norm = [T.norm(k) for k in keywords]
    low = jd.lower()
    for row, items in facts["skills"].items():
        for item in items:
            plain = re.sub(r"\s*\(.*?\)", "", item).lower()
            alias = facts["aliases"].get(item)
            score = 0
            same = {T.norm(s) for s in facts.get("synonyms", {}).get(item, [])}
            for k in kw_norm:
                if k in same:
                    score += 8  # the job names this skill by another name: it must make the resume
                elif k and (k in T.norm(item) or T.norm(plain) in k or (alias and re.search(alias, k, re.I))):
                    score += 5
            if re.search(r"(?<![a-z0-9])" + re.escape(plain) + r"(?![a-z0-9])", low):
                score += 3
            elif alias and re.search(alias, low, re.I):
                score += 1
            scored[(row, item)] = score
    return scored


def offline_choice(facts, jd):
    low = jd.lower()
    score = {k: sum(low.count(t) > 0 for t in v["tags"]) for k, v in facts["sentences"].items()}
    opener = "agentic" if len(re.findall(r"agent", low)) > 3 else \
        "platform" if len(re.findall(r"platform|infrastructure", low)) > 6 else \
        "data" if re.search(r"data scien", low) else "ml"
    return opener, sorted(score, key=lambda k: -score[k])[:8]


def offline_keywords(facts, jd):
    """Requirement phrases visible in the posting: approved skills it names plus common tools the resume lacks."""
    other = ["Rust", "Scala", "Golang", "React", "JavaScript", "Snowflake", "Airflow", "Salesforce", "computer vision",
             "recommendation systems", "ranking", "robotics", "CUDA", "Terraform", "Kafka", "dbt", "Tableau"]
    names = [re.sub(r"\s*\(.*?\)", "", i) for items in facts["skills"].values() for i in items] + other
    found = [n for n in names if re.search(r"(?<![A-Za-z0-9])" + re.escape(n) + r"(?![A-Za-z0-9])", jd, re.I)]
    return found[:18]


SUMMARY_LINES = 7  # build_base_resume.py reserves this much


def lines_for(text, x0=36):
    return len(T.wrap([(text, T.R)], x0, 0))


def build_summary(facts, opener, sentence_ids, jd_skills, box_x):
    """opener + as many chosen sentences as fit + a 'Hands-on with' sentence of job-named skills + closer."""
    head = facts["openers"].get(opener) or facts["openers"]["ml"]
    named = []
    for s in jd_skills:
        short = re.sub(r"\s*\(.*?\)", "", s)
        if not any(short.lower() in x.lower() or x.lower() in short.lower() for x in named):
            named.append(short)
    named = [n for n in named if n not in ("Python", "TypeScript", "Java", "C++", "AWS", "GCP", "Azure")][:6]
    hands = ("Hands-on with " + ", ".join(named[:-1]) + " and " + named[-1] + ".") if len(named) > 1 else ""
    tail = [x for x in (hands, facts["closers"]["languages"]) if x]
    ids = sorted((i for i in sentence_ids if i in facts["sentences"]), key=lambda i: i not in facts.get("always_first", []))
    pool = [facts["sentences"][i]["text"] for i in ids]
    pool += [v["text"] for v in facts["sentences"].values() if v["text"] not in pool]  # fillers if needed
    body = []
    for sentence in pool:
        candidate = " ".join([head] + body + [sentence] + tail)
        if len(candidate.split()) < T.MAX_SUMMARY_WORDS and lines_for(candidate, box_x) <= SUMMARY_LINES:
            body.append(sentence)
        if len(" ".join([head] + body + tail).split()) >= 86:
            break
    text = " ".join([head] + body + tail)
    extra = facts["closers"]["mentorship"]
    if len((text + " " + extra).split()) < T.MAX_SUMMARY_WORDS and lines_for(text + " " + extra, box_x) <= SUMMARY_LINES:
        text += " " + extra
    return text


def skill_lines(rows, box_x):
    return sum(len(T.wrap([(T.BULLET, T.R), (label + ":", T.B), (items, T.R)], box_x, 11)) for label, items in rows)


def build_skills(facts, scored, box_x, min_lines, max_lines):
    """Most relevant rows and items first, grown until the box is filled, within the anti-stuffing limits."""
    row_score = {row: sum(sorted((s for (r, _), s in scored.items() if r == row), reverse=True)[:5])
                 for row in facts["skills"]}
    order = sorted(facts["skills"], key=lambda r: (-row_score[r], list(facts["skills"]).index(r)))[:T.MAX_SKILL_ROWS]
    ranked = {r: sorted(facts["skills"][r], key=lambda i: (-scored[(r, i)], facts["skills"][r].index(i)))
              for r in order}
    # job-named items first (all rows), then fillers row by row
    queue = sorted(((r, i) for r in order for i in ranked[r]),
                   key=lambda x: (-scored[x], ranked[x[0]].index(x[1]), order.index(x[0])))
    seeds = [(r, i) for r in order for i in ranked[r][:3]]
    chosen = {r: [] for r in order}

    def rows():
        return [[r, ", ".join(chosen[r])] for r in order if chosen[r]]

    for r, item in seeds + [q for q in queue if q not in seeds]:
        total = sum(len(v) for v in chosen.values())
        if total >= T.MAX_SKILL_ITEMS:
            break
        if len(chosen[r]) >= T.MAX_ITEMS_PER_ROW or item in chosen[r]:
            continue
        chosen[r].append(item)
        n = skill_lines(rows(), box_x)
        if n > max_lines:
            chosen[r].pop()
        elif n >= max_lines and scored[(r, item)] == 0:
            break
    return rows()


def headline_for(title):
    head = re.sub(r"\s+", " ", re.sub(r"[(\[].*?[)\]]", " ", title)).strip(" -|,")
    while T.B.text_length(head, T.FS) > 420 and re.search(r"\s[-–|]\s|,\s", head):
        head = re.split(r"\s[-–|]\s(?!.*(\s[-–|]\s|,\s))|,\s(?!.*(\s[-–|]\s|,\s))", head)[0].strip()
    words = head.split()
    while T.B.text_length(" ".join(words), T.FS) > 420:
        words.pop()
    return " ".join(words)


def build_spec(facts, job, choice, boxes):
    """choice = {"keywords", "opener", "sentences"}; returns a tailor_resume spec built only from approved facts."""
    jd = job["jd"]
    keywords, seen = [], set()
    for k in choice.get("keywords") or []:
        k = str(k).strip()
        # only phrases the posting really contains
        if k and len(k.split()) <= 5 and T.norm(k) in T.norm(jd) and T.norm(k) not in seen:
            seen.add(T.norm(k))
            keywords.append(k)
    if len(keywords) < 4:
        keywords = offline_keywords(facts, jd) or ["Python"]
    opener, ids = choice.get("opener"), [i for i in choice.get("sentences") or [] if i in facts["sentences"]]
    if opener not in facts["openers"] or not ids:
        opener, ids = offline_choice(facts, jd)
    scored = rank_skills(facts, jd, keywords)
    jd_skills = [i for (_, i), s in sorted(scored.items(), key=lambda x: -x[1]) if s >= 5]
    (sx, kx, kmin, kmax) = boxes
    summary = build_summary(facts, opener, ids, jd_skills, sx)
    skills = build_skills(facts, scored, kx, kmin, kmax)
    spec = dict(file=job["file"], headline=headline_for(job.get("title", "")), summary=summary, skills=skills,
                keywords=keywords)
    text = T.norm(summary + " " + " ".join(f"{a} {b}" for a, b in skills) + " " + spec["headline"])
    base = T.norm("\n".join(p.get_text() for p in T.pymupdf.open(BASE_PDF)))
    body = base[base.find("experience"):base.find("technical knowledge")]  # untouched resume sections also count
    full = text + " " + body

    def present(phrase):
        return re.search(r"(?<![a-z0-9])" + re.escape(T.norm(phrase)) + r"(?![a-z0-9])", full) is not None

    on_resume = {i for _, items in skills for i in items.split(", ")}
    equivalent = {T.norm(s) for item, names in facts.get("synonyms", {}).items() if item in on_resume for s in names}
    spec["gaps"] = [k for k in keywords if not present(k) and T.norm(k) not in equivalent]
    return spec


def layout_boxes():
    doc = T.pymupdf.open(BASE_PDF)
    s = T.locate_section(doc, "SUMMARY", "EXPERIENCE")
    k = T.locate_section(doc, "TECHNICAL KNOWLEDGE", "EDUCATION")
    kmax = int((k["bot"] - 2 - k["y"]) // T.LEAD) + 1
    return s["x"], k["x"], kmax - T.GAP_OK[1], kmax


def run_tailor(specs, out_dir, overwrite):
    path = os.path.join(out_dir, "_gen_specs.json")
    with open(path, "w", encoding="utf8") as f:
        json.dump(specs, f, indent=1)
    cmd = [sys.executable, TAILOR, "--jobs", path, "--out", out_dir, "--base", BASE_PDF, "--min-coverage", "0"]
    if overwrite:
        cmd.append("--overwrite")
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout or "") + (p.stderr or "")
    res = {}
    for line in out.splitlines():
        m = re.match(r"(PASS|FAIL|SKIP) (\S+?)\.pdf ?(.*)", line.strip())
        if m:
            raw = re.search(r"all-keywords (\d+)%", m.group(3))
            res[m.group(2)] = dict(status=m.group(1), ats=int(raw.group(1)) if raw else None, detail=m.group(3))
    return res, out, path


def main():
    W.load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--out", default=os.path.join(W.day_dir(), "resumes"))
    ap.add_argument("--model", default=os.environ.get("OPENAI_MODEL") or "gpt-4o")
    ap.add_argument("--min-coverage", type=float, default=90.0)
    ap.add_argument("--report")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--keep-specs", action="store_true")
    ap.add_argument("--rounds", type=int, help=argparse.SUPPRESS)  # accepted for older commands
    a = ap.parse_args()
    with open(FACTS, encoding="utf8") as f:
        facts = json.load(f)
    with open(a.jobs, encoding="utf8") as f:
        jobs = json.load(f)
    client = None
    if not a.offline:
        key = load_key()
        if key:
            from openai import OpenAI
            client = OpenAI(api_key=key)
        else:
            print("no OpenAI key found: selecting content offline")
    boxes = layout_boxes()
    specs, how, errors = [], {}, {}
    for j in jobs:
        j.setdefault("file", slug(j.get("title", ""), j.get("company", "")))
        if not (j.get("jd") or "").strip():
            errors[j["file"]] = "job has no 'jd' text"
            continue
        choice, how[j["file"]] = None, "offline"
        if client:
            try:
                choice, how[j["file"]] = ask_model(client, a.model, j, facts), a.model
            except Exception as ex:
                print(f"OpenAI call failed for {j['file']} ({type(ex).__name__}: {str(ex)[:120]}); selecting offline")
        if choice is None:
            opener, ids = offline_choice(facts, j["jd"])
            choice = dict(keywords=offline_keywords(facts, j["jd"]), opener=opener, sentences=ids)
        specs.append(build_spec(facts, j, choice, boxes))
    os.makedirs(a.out, exist_ok=True)
    res, out, path = run_tailor(specs, a.out, a.overwrite) if specs else ({}, "", None)
    print(out.strip())
    if path and not a.keep_specs and os.path.exists(path):
        os.remove(path)

    report = []
    by_file = {s["file"]: s for s in specs}
    for j in jobs:
        f = j["file"]
        r, spec = res.get(f, {}), by_file.get(f, {})
        total = len(spec.get("keywords") or [])
        cover = round(100 * (total - len(spec.get("gaps", []))) / total) if total and r else None
        pdf = os.path.join(a.out, f + ".pdf")
        # fixed-vocabulary score that does not depend on which keywords were picked (the tracker's ATS figure)
        independent = A.score(j["jd"], pdf)[0] if j.get("jd") and os.path.exists(pdf) else None
        if how.get(f) == "offline":
            cover = independent  # offline keywords come from the approved list, so they would flatter the resume
        report.append(dict(file=f + ".pdf", company=j.get("company"), title=j.get("title"), url=j.get("url"),
                           status=r.get("status", "ERROR"), pdf=pdf, ats_score=independent,
                           coverage=cover, below_target=(cover is not None and cover < a.min_coverage),
                           gaps=spec.get("gaps", []), selected_by=how.get(f),
                           problems=r.get("detail") if r.get("status") == "FAIL" else None, errors=errors.get(f)))
    print("\n=== RESUME REPORT ===  cover = job requirements honestly present, ats = own_ats.py score (tracker)")
    print("status cover   ats  file")
    for r in report:
        print(f"{r['status']:6} {str(r['coverage'] if r['coverage'] is not None else '-'):>5} "
              f"{str(r['ats_score'] if r['ats_score'] is not None else '-'):>5}  {r['file']}"
              + (f"  gaps: {', '.join(r['gaps'])}" if r["gaps"] else "")
              + (f"  <- {r['problems'] or r['errors']}" if r["problems"] or r["errors"] else ""))
    ok = sum(r["status"] in ("PASS", "SKIP") for r in report)
    print(f"{ok}/{len(report)} resumes built in {a.out}; "
          f"{sum(bool(r['below_target']) for r in report)} below {a.min_coverage:.0f}% coverage (ask before applying)")
    W.log("Resumes", f"{ok} of {len(report)} built" + "".join(f"; FAILED {r['file']}" for r in report if r["status"] not in ("PASS", "SKIP")), resumes=sum(r["status"] == "PASS" for r in report))
    if a.report:
        with open(a.report, "w", encoding="utf8") as f:
            json.dump(report, f, indent=1)
        print("report: " + a.report)
    sys.exit(0 if ok == len(report) else 1)


if __name__ == "__main__":
    main()
