"""Build base_resume.pdf from resume.json + resume_facts.json, in the layout tailor_resume.py edits per job.

  python build_base_resume.py [--out other.pdf]

Headline, SUMMARY and TECHNICAL KNOWLEDGE are placeholders sized to be rewritten for each job; everything else is
copied into every tailored resume unchanged, so check the PDF by eye once.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import generate_resumes as G  # noqa: E402
import tailor_resume as T  # noqa: E402

W, pymupdf = T.W, T.pymupdf
LEFT, TOP, BOTTOM, L = 47.0, 48.0, 762.0, T.LEAD


class Page:
    def __init__(self):
        self.doc = pymupdf.open()
        self.new()

    def new(self):
        self.page, self.y = self.doc.new_page(width=612, height=792), TOP

    def need(self, lines):
        if self.y + (lines - 1) * L > BOTTOM:
            self.new()

    def put(self, text, x=LEFT, font=T.R, size=T.FS, right=None):
        if right is not None:
            x = right - font.text_length(text, size)
        tw = pymupdf.TextWriter(self.page.rect)
        tw.append((x, self.y), text, font=font, fontsize=size)
        tw.write_text(self.page)
        return pymupdf.Rect(x, self.y - size, x + font.text_length(text, size), self.y + 3)

    def heading(self, text, lines_after=2):
        self.y += 8
        self.need(1 + lines_after)
        self.put(text, font=T.B)
        self.page.draw_line((LEFT, self.y + 3.5), (T.HEAD_RIGHT, self.y + 3.5), width=0.6)
        self.y += L + 5

    def row(self, left, right, font):
        self.put(left, font=font)
        if right:
            self.put(right, font=font, right=T.HEAD_RIGHT)
        self.y += L

    def bullet(self, text):
        lines = T.wrap([(T.BULLET, T.R), (text, T.R)], LEFT, 11)
        for i, line in enumerate(lines):
            self.need(1)
            T.draw_lines(self.page, [line], LEFT + (11 if i else 0), self.y, 0)
            self.y += L


def build(resume, facts, out):
    p = Page()
    p.y = 48
    p.put(resume["name"], font=T.B, size=17, right=T.HEAD_RIGHT)
    for text, font in ((resume["headline"], T.B), ("  |  ".join(resume["contact"]), T.R)):
        p.y += 14
        p.put(text, font=font, right=T.HEAD_RIGHT)
    for link in resume.get("links", []):
        p.y += 13
        box = p.put(link["text"], right=T.HEAD_RIGHT)
        p.page.insert_link({"kind": pymupdf.LINK_URI, "from": box, "uri": link["url"]})
    p.y += 10

    p.heading("SUMMARY", G.SUMMARY_LINES)
    summary = G.build_summary(facts, next(iter(facts["openers"])), list(facts["sentences"]), [], LEFT)
    T.draw_lines(p.page, T.wrap([(summary, T.R)], LEFT, 0), LEFT, p.y, 0)
    p.y += G.SUMMARY_LINES * L

    p.heading("EXPERIENCE", 4)
    for job in resume["experience"]:
        p.need(4)
        p.row(job["company"], job["dates"], T.B)
        p.row(job["title"], job.get("location", ""), T.R)
        for b in job["bullets"]:
            p.bullet(b)
        p.y += 4

    # every approved skill, within the per-resume limits; tailored resumes pick from these for each job
    rows, total = [], 0
    for label, items in list(facts["skills"].items())[:T.MAX_SKILL_ROWS]:
        items = items[:min(T.MAX_ITEMS_PER_ROW, T.MAX_SKILL_ITEMS - total)]
        if items:
            rows.append((label, ", ".join(items)))
            total += len(items)
    size = min(12, G.skill_lines(rows, LEFT))
    p.heading("TECHNICAL KNOWLEDGE", size + 4)  # the EDUCATION heading must land on the same page
    start = p.y
    for label, items in rows:
        lines = T.wrap([(T.BULLET, T.R), (label + ":", T.B), (items, T.R)], LEFT, 11)
        if p.y + (len(lines) - 1) * L > start + (size - 1) * L + 1:
            break
        T.draw_lines(p.page, lines, LEFT, p.y, 11)
        p.y += len(lines) * L
    p.y = start + size * L

    p.heading("EDUCATION")
    for e in resume["education"]:
        p.need(2)
        p.row(e["school"], e.get("dates", ""), T.B)
        p.row(e["degree"], e.get("location", ""), T.R)
    for sec in resume.get("extra_sections", []):
        p.heading(sec["heading"])
        for b in sec["items"]:
            p.bullet(b)
    p.doc.save(out, garbage=4, deflate=True)
    # fail here, not on the first job, if the tailoring step could not work with this file
    doc = pymupdf.open(out)
    T.locate_headline(doc)
    T.locate_section(doc, "SUMMARY", "EXPERIENCE")
    T.locate_section(doc, "TECHNICAL KNOWLEDGE", "EDUCATION")
    return len(doc)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=W.BASE_PDF)
    a = ap.parse_args()
    with open(W.RESUME_JSON, encoding="utf-8") as f:
        resume = json.load(f)
    with open(W.FACTS, encoding="utf-8") as f:
        facts = json.load(f)
    print(f"{a.out}: {build(resume, facts, a.out)} page(s)")


if __name__ == "__main__":
    main()
