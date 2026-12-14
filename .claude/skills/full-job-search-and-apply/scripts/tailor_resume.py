#!/usr/bin/env python
"""Tailor the base resume PDF per job: rewrite ONLY the headline, SUMMARY and TECHNICAL KNOWLEDGE.

Everything else (name, contact line, links, experience, education, patents, fonts, layout) is kept
unchanged from base_resume.pdf, which build_base_resume.py makes from resume.json.

Reading order: the new text is placed in the PDF content stream exactly where the old text was
(page = base-page band | new text | base-page band ...), so text extractors that read in file order
(pypdf, PyMuPDF default, Tika) see Summary after the SUMMARY heading and Skills after TECHNICAL KNOWLEDGE.
Old text is removed from the bands by redaction, so no hidden/duplicate text remains.

Usage:  python tailor_resume.py --jobs jobs.json --out <Resumes_folder> [--base my-info/base_resume.pdf] [--min-coverage 90]

jobs.json = list of:
  {
    "file":     "Senior_ML_Engineer_Acme",          # output name without .pdf (Title_Company)
    "headline": "Senior Machine Learning Engineer, GenAI",   # line under the name; the JD's role title
    "summary":  "plain text, under 100 words",
    "skills":   [["Programming Languages", "Python, TypeScript, Java, C++"], ...],   # [label, items]
    "keywords": ["pytorch", "rag", "kubernetes", ...],   # the JD's must-have terms (hard skills, tools, domains)
    "gaps":     ["scala"]    # OPTIONAL: JD keywords the candidate genuinely does NOT have (never stuffed; reported)
  }

Fill rules: the summary (aim 85-99 words) and skills must nearly fill their boxes (no big blank gaps).
Anti-stuffing rules: summary < 100 words; skills <= 8 rows, <= 8 items/row, <= 40 items, no repeated item.
Checks per output (exit code 1 if any fail): page count == base, summary/skills fit their original boxes,
headline fits one line, all other page text identical to base, content-stream reading order correct,
no number in summary/skills absent from the base resume (no invented metrics), keyword coverage
>= --min-coverage over (keywords - gaps); raw coverage over ALL keywords is also reported.
Failing outputs are deleted. Existing output files are never overwritten unless --overwrite.
"""
import argparse
import json
import os
import re
import sys

import pymupdf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402
FS, LEAD = 12.0, 14.3
R, B = pymupdf.Font("tiro"), pymupdf.Font("tibo")
NUM_RE = re.compile(r"\d[\d,.]*\+?%?K?")
BULLET = "•"
X1 = 567.0
HEAD_RIGHT = 565.2
MAX_SUMMARY_WORDS = 100  # summary must be UNDER this
MAX_SKILL_ROWS, MAX_SKILL_ITEMS, MAX_ITEMS_PER_ROW = 8, 40, 8
GAP_OK = 1, 3  # summary / skills may end this many lines short of their boxes - no big blank gaps


def box_lines(sec):
    """Text lines that fit in a section's box on the base resume."""
    return int((sec["bot"] - 2 - sec["y"]) // LEAD) + 1
SPLIT = r",\s*(?![^()]*\))"  # split on commas outside parentheses


def norm(t):
    return re.sub(r"[^a-z0-9+#.]+", " ", t.lower()).strip()


def page_lines(page):
    out = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            out.append(l)
    return sorted(out, key=lambda l: (l["bbox"][1], l["bbox"][0]))


def locate_section(doc, start, end):
    """dict(page, top, bot, x, y): body between two exact-case heading lines."""
    for pno, page in enumerate(doc):
        ls = page_lines(page)
        txt = lambda l: "".join(s["text"] for s in l["spans"]).strip()
        s = [l for l in ls if txt(l) == start]
        e = [l for l in ls if txt(l) == end]
        if s and e:
            top, bot = s[0]["bbox"][3] + 1.5, e[0]["bbox"][1] - 1
            body = [l for l in ls if top <= l["bbox"][1] and l["bbox"][3] <= bot]
            first = body[0]
            return dict(page=pno, top=top, bot=bot, x=first["bbox"][0], y=first["spans"][0]["origin"][1])
    raise ValueError(f"headings {start!r}/{end!r} not found on one page")


def locate_headline(doc):
    ls = page_lines(doc[0])
    name, head, contact = ls[0], ls[1], ls[2]
    return dict(page=0, top=name["bbox"][3] + 0.5, bot=contact["bbox"][1] - 0.5, x=0.0,
                y=head["spans"][0]["origin"][1])


def wrap(runs, x0, indent):
    """runs = [(text, font)] -> list of lines, each a list of (word, font); greedy wrap."""
    words = [(w, f) for t, f in runs for w in t.split(" ") if w]
    lines, cur, width = [], [], 0.0
    for w, f in words:
        limit = X1 - (x0 + (indent if lines else 0))
        if cur and width + f.text_length(w, FS) > limit:
            lines.append(cur)
            cur, width = [], 0.0
        cur.append((w, f))
        width += f.text_length(w + " ", FS)
    if cur:
        lines.append(cur)
    return lines


def draw_lines(page, lines, x0, y, indent):
    tw = pymupdf.TextWriter(page.rect)
    for i, ln in enumerate(lines):
        x = x0 + (indent if i else 0)
        for w, f in ln:
            tw.append((x, y), w, font=f, fontsize=FS)
            x += f.text_length(w + " ", FS)
        y += LEAD
    tw.write_text(page)


def band_pdf(base_path, pno, band_top, band_bot):
    """Copy of the base with everything on page pno outside [band_top, band_bot] redacted away."""
    d = pymupdf.open(base_path)
    pg = d[pno]
    W, H = pg.rect.width, pg.rect.height
    if band_top > 0:
        pg.add_redact_annot(pymupdf.Rect(0, 0, W, band_top), fill=False)
    if band_bot < H:
        pg.add_redact_annot(pymupdf.Rect(0, band_bot, W, H), fill=False)
    pg.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    return d


ALLOW_UNLISTED = False


def unapproved_skills(items):
    """Skill items that are not written in resume_facts.json (the approved, true list)."""
    path = W.FACTS
    if ALLOW_UNLISTED or not os.path.exists(path):
        return []
    with open(path, encoding="utf8") as f:
        approved = {norm(i) for row in json.load(f)["skills"].values() for i in row}
    return [i for i in items if norm(i) not in approved]


def check_inputs(job, sec_s, sec_k, base_headline_ok=True):
    problems = []
    head = job.get("headline", "").strip()
    if not head:
        problems.append("headline missing")
    elif B.text_length(head, FS) > 420:
        problems.append(f"headline too long for one line ({len(head)} chars)")
    words = len(job["summary"].split())
    if words >= MAX_SUMMARY_WORDS:
        problems.append(f"summary has {words} words, must be under {MAX_SUMMARY_WORDS}")
    rows = job["skills"]
    items = [i.strip() for _, t in rows for i in re.split(SPLIT, t) if i.strip()]
    low = [norm(i) for i in items]
    dup = sorted({i for i in low if low.count(i) > 1})
    if len(rows) > MAX_SKILL_ROWS:
        problems.append(f"{len(rows)} skill rows, max {MAX_SKILL_ROWS}")
    if len(items) > MAX_SKILL_ITEMS:
        problems.append(f"{len(items)} skill items, max {MAX_SKILL_ITEMS} (keyword stuffing)")
    if any(len(re.split(SPLIT, t)) > MAX_ITEMS_PER_ROW for _, t in rows):
        problems.append(f"a skill row has more than {MAX_ITEMS_PER_ROW} items (keyword stuffing)")
    if dup:
        problems.append(f"repeated skill items (stuffing): {dup}")
    unlisted = unapproved_skills(items)
    if unlisted:
        problems.append(f"skills not in resume_facts.json (unsupported claims): {unlisted}")
    return problems


def build(base_path, job, out_path):
    base = pymupdf.open(base_path)
    sec_h = locate_headline(base)
    sec_s = locate_section(base, "SUMMARY", "EXPERIENCE")
    sec_k = locate_section(base, "TECHNICAL KNOWLEDGE", "EDUCATION")
    problems = check_inputs(job, sec_s, sec_k)
    s_lines = wrap([(job["summary"], R)], sec_s["x"], 0)
    k_blocks = [wrap([(BULLET, R), (label + ":", B), (items, R)], sec_k["x"], 11) for label, items in job["skills"]]
    k_n = sum(len(b) for b in k_blocks)
    if sec_s["y"] + (len(s_lines) - 1) * LEAD > sec_s["bot"] - 2:
        problems.append(f"summary too long: {len(s_lines)} lines, box fits {int((sec_s['bot'] - 2 - sec_s['y']) // LEAD) + 1}")
    if sec_k["y"] + (k_n - 1) * LEAD > sec_k["bot"] - 2:
        problems.append(f"skills too long: {k_n} lines, box fits {int((sec_k['bot'] - 2 - sec_k['y']) // LEAD) + 1}")
    min_s, min_k = box_lines(sec_s) - GAP_OK[0], box_lines(sec_k) - GAP_OK[1]
    if len(s_lines) < min_s:
        problems.append(f"summary too short: {len(s_lines)} lines, need >= {min_s} (aim 85-99 words) to avoid a blank gap")
    if k_n < min_k:
        problems.append(f"skills too short: {k_n} lines, need >= {min_k} (add more REAL skill rows/items, within the anti-stuffing limits) to avoid a blank gap")
    if problems:
        return problems, None

    head = job["headline"].strip()

    def draw_headline(pg):
        tw = pymupdf.TextWriter(pg.rect)
        tw.append((HEAD_RIGHT - B.text_length(head, FS), sec_h["y"]), head, font=B, fontsize=FS)
        tw.write_text(pg)

    def draw_summary(pg):
        draw_lines(pg, s_lines, sec_s["x"], sec_s["y"], 0)

    def draw_skills(pg):
        y = sec_k["y"]
        for blk in k_blocks:
            draw_lines(pg, blk, sec_k["x"], y, 11)
            y += len(blk) * LEAD

    regions = [(sec_h, draw_headline), (sec_s, draw_summary), (sec_k, draw_skills)]
    out = pymupdf.open()
    for pno, bpage in enumerate(base):
        W, H = bpage.rect.width, bpage.rect.height
        npg = out.new_page(width=W, height=H)
        regs = sorted((r for r in regions if r[0]["page"] == pno), key=lambda r: r[0]["top"])
        edges = [0.0] + [v for r, _ in regs for v in (r["top"], r["bot"])] + [H]
        for i in range(len(regs) + 1):
            band = band_pdf(base_path, pno, edges[2 * i], edges[2 * i + 1])
            npg.show_pdf_page(npg.rect, band, pno)
            band.close()
            if i < len(regs):
                regs[i][1](npg)
        for lk in bpage.get_links():
            if lk.get("uri"):
                npg.insert_link({"kind": pymupdf.LINK_URI, "from": lk["from"], "uri": lk["uri"]})
    out.save(out_path, garbage=4, deflate=True)
    return problems, (sec_h, sec_s, sec_k)


def verify(base_path, out_path, job, secs, min_cov):
    problems = []
    b, o = pymupdf.open(base_path), pymupdf.open(out_path)
    if len(o) != len(b):
        problems.append(f"page count {len(o)} != base {len(b)}")
        return problems, 0, 0, []
    cuts_by_page = {}
    for s in secs:
        cuts_by_page.setdefault(s["page"], []).append((s["top"], s["bot"]))

    def outside(doc):
        words = []
        for pno, page in enumerate(doc):
            cuts = cuts_by_page.get(pno, [])
            for w in page.get_text("words"):
                cy = (w[1] + w[3]) / 2
                if not any(t <= cy <= bt for t, bt in cuts):
                    words.append((pno, round(cy / 3), w[0], w[4]))
        return norm(" ".join(w[3] for w in sorted(words)))

    if outside(b) != outside(o):
        problems.append("text outside headline/Summary/Technical Knowledge differs from base")

    # reading order in content-stream (unsorted) extraction
    def between(pno, a, z, snippet):
        t = "\n".join(l.strip() for l in o[pno].get_text().splitlines())
        ia, iz = t.find("\n" + a + "\n"), t.find("\n" + z + "\n")
        isn = t.find(snippet, max(ia, 0))  # search AFTER the heading; the snippet may repeat the headline
        return ia >= 0 and iz > ia and ia < isn < iz

    first = lambda s, n: " ".join(s.split()[:n])
    if not between(secs[1]["page"], "SUMMARY", "EXPERIENCE", first(job["summary"], 4)):
        problems.append("summary not in correct reading order")
    if not between(secs[2]["page"], "TECHNICAL KNOWLEDGE", "EDUCATION", job["skills"][0][0] + ":"):
        problems.append("skills not in correct reading order")
    t0 = "\n".join(l.strip() for l in o[0].get_text().splitlines())
    top = ["".join(s["text"] for s in l["spans"]).strip() for l in page_lines(b[0])[:3]]  # name, headline, contact
    ih, ic = t0.find(job["headline"].strip()), t0.find(top[2])
    if not (0 <= t0.find(top[0]) < ih < ic):
        problems.append("headline not in correct reading order")

    full = norm(" ".join(p.get_text() for p in o))
    base_nums = set(NUM_RE.findall(" ".join(p.get_text() for p in b)))
    new_text = job["summary"] + " " + " ".join(i for _, i in job["skills"])
    bad = sorted(n for n in set(NUM_RE.findall(new_text)) if n not in base_nums)
    if bad:
        problems.append(f"numbers not in base resume (invented?): {bad}")
    gaps = {norm(g) for g in job.get("gaps", [])}
    kws = [k for k in job.get("keywords", []) if norm(k)]

    def has(k):
        return re.search(r"(?<![a-z0-9])" + re.escape(norm(k)) + r"(?![a-z0-9])", full) is not None

    scored = [k for k in kws if norm(k) not in gaps]
    missing = [k for k in scored if not has(k)]
    cov = 100.0 * (len(scored) - len(missing)) / max(1, len(scored))
    raw_missing = [k for k in kws if not has(k)]
    raw = 100.0 * (len(kws) - len(raw_missing)) / max(1, len(kws))
    if not kws:
        problems.append("no keywords supplied")
    if cov < min_cov:
        problems.append(f"keyword coverage {cov:.0f}% < {min_cov:.0f}%, missing {missing}")
    return problems, cov, raw, raw_missing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--base", default=W.BASE_PDF)
    ap.add_argument("--min-coverage", type=float, default=90.0)
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--allow-unlisted-skills", action="store_true",
                    help="skip the approved-skills check (only for skills the user has just confirmed)")
    a = ap.parse_args()
    global ALLOW_UNLISTED
    ALLOW_UNLISTED = a.allow_unlisted_skills
    jobs = json.load(open(a.jobs, encoding="utf8"))
    os.makedirs(a.out, exist_ok=True)
    failed = 0
    for job in jobs:
        out = os.path.join(a.out, job["file"] + ".pdf")
        if os.path.exists(out) and not a.overwrite:
            print(f"SKIP {job['file']}.pdf exists")
            continue
        cov = raw = 0
        miss = []
        try:
            probs, secs = build(a.base, job, out)
            if not probs:
                probs, cov, raw, miss = verify(a.base, out, job, secs, a.min_coverage)
        except Exception as ex:  # noqa
            probs = [f"error: {ex}"]
        if probs and os.path.exists(out):
            os.remove(out)  # never leave a failing resume where the apply stage could pick it up
        failed += bool(probs)
        print(f"{'FAIL' if probs else 'PASS'} {job['file']}.pdf coverage={cov:.0f}% "
              f"(all-keywords {raw:.0f}%, not-in-resume {miss}) {'; '.join(probs)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
