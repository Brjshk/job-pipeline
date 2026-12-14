#!/usr/bin/env python
"""
Build the senior_ai_ds_jobs_YYYY-MM-DD.xlsx report for the job-hunter-senior-ai-ds skill.

Input: a single JSON file (see references/output_schema.md for the exact shape) containing:
  - search_date
  - jobs: [ {..job record.., "category": one of
        "top_match" | "qualified" | "salary_undisclosed" | "date_unverified" | "excluded" } ]
  - summary: { ... key counters ... }
  - source_status: [ {"source": str, "status": str, "listings_found": int} ]

Usage:
  python build_xlsx.py --input jobs.json --output senior_ai_ds_jobs_2026-09-04.xlsx

This script only formats and lays out data it is given. It never invents, estimates,
or backfills missing fields — a missing value must already be "Not specified" /
"Not verified" in the input JSON before it reaches this script.
"""
import argparse
import json
import sys
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.formatting.rule import CellIsRule

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)
TOP_MATCH_FILL = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
WRAP = Alignment(wrap_text=True, vertical="top")
THIN_BORDER = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)

CURRENCY_FMT = '"$"#,##0'
HOURLY_FMT = '"$"#,##0.00"/hr"'
DATE_FMT = "yyyy-mm-dd"

WRAP_COLUMNS = {"Key Skills", "Match Reason", "AI/ML Focus", "Source Platforms",
                "Job Title", "Reason", "Reason Salary Not Verified",
                "Reason Date Could Not Be Verified", "Failed Filter", "Notes",
                "Exclusion Reason"}
CURRENCY_COLUMNS = {"Salary Min", "Salary Max"}
HOURLY_COLUMNS = {"Hourly Rate"}
DATE_COLUMNS = {"Job Posted Date", "Posted Date"}
URL_COLUMNS = {"Primary Job URL", "Direct Apply URL", "Primary URL", "URL"}

TOP_MATCHES_COLS = [
    "Rank", "Match Score", "Job Title", "Company", "Job Type", "Remote/Hybrid",
    "Location", "Distance (miles)", "Salary Min", "Salary Max",
    "Salary Period", "Hourly Rate", "Salary Status", "Experience Required",
    "Job Posted Date", "Job Age Days", "Primary Job URL", "Direct Apply URL", "Detected ATS", "Source Platforms",
    "Job ID", "Key Skills", "AI/ML Focus", "Match Reason",
]
ALL_MATCHES_COLS = TOP_MATCHES_COLS[:2] + ["Match Status"] + TOP_MATCHES_COLS[2:] + ["Failed Filter", "Exclusion Reason"]
SALARY_UNDISCLOSED_COLS = [
    "Job Title", "Company", "Location", "Remote/Hybrid", "Experience Required",
    "Posted Date", "Job Age", "Primary URL", "Source", "Key Skills",
    "Match Score", "Reason Salary Not Verified",
]
DATE_UNVERIFIED_COLS = [
    "Job Title", "Company", "Location", "Remote/Hybrid", "Salary", "Experience",
    "URL", "Source", "Reason Date Could Not Be Verified",
]
EXCLUDED_COLS = [
    "Job Title", "Company", "Location", "Salary", "Experience", "Posted Date",
    "URL", "Source", "Failed Filter", "Reason",
]
SUMMARY_ROWS = [
    "Search Date", "Total Listings Inspected", "Total Fresh Listings",
    "Total Matching Listings", "Remote Matches", "Hybrid Matches",
    "Salary >= $180K Matches", "Hourly >= $80 Matches", "8-10 Year Matches",
    "Jobs Excluded", "Duplicate Jobs Removed", "Sources Searched", "Companies Searched",
]


def _get(job, key, default="Not specified"):
    v = job.get(key, default)
    return default if v in (None, "") else v


def style_header(ws, ncols):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"


def autosize(ws, headers, max_width=60, min_width=10):
    for idx, header in enumerate(headers, start=1):
        col_letter = get_column_letter(idx)
        longest = len(str(header))
        for row in ws.iter_rows(min_col=idx, max_col=idx, min_row=2):
            for cell in row:
                if cell.value is not None:
                    longest = max(longest, min(len(str(cell.value)), max_width))
        ws.column_dimensions[col_letter].width = max(min_width, min(longest + 2, max_width))


def apply_table(ws, name, ncols, nrows):
    if nrows < 1:
        return
    last_col = get_column_letter(ncols)
    ref = f"A1:{last_col}{nrows + 1}"
    table = Table(displayName=name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium9", showRowStripes=True, showFirstColumn=False,
    )
    ws.add_table(table)


def _safe_sheet_title(title):
    for ch in '/\\?*[]:':
        title = title.replace(ch, "-")
    return title[:31]


def write_sheet(wb, title, headers, rows, key_map, hyperlink_cols=None, highlight_score_col=None):
    ws = wb.create_sheet(_safe_sheet_title(title))
    ws.append(headers)
    style_header(ws, len(headers))
    hyperlink_cols = hyperlink_cols or []

    for row in rows:
        values = [row.get(h, "Not specified") for h in headers]
        ws.append(values)

    for r in range(2, len(rows) + 2):
        for c, header in enumerate(headers, start=1):
            cell = ws.cell(row=r, column=c)
            cell.border = THIN_BORDER
            if header in WRAP_COLUMNS:
                cell.alignment = WRAP
            if header in CURRENCY_COLUMNS and isinstance(cell.value, (int, float)):
                cell.number_format = CURRENCY_FMT
            if header in HOURLY_COLUMNS and isinstance(cell.value, (int, float)):
                cell.number_format = HOURLY_FMT
            if header in DATE_COLUMNS and isinstance(cell.value, str):
                try:
                    dt = datetime.strptime(cell.value, "%Y-%m-%d")
                    cell.value = dt
                    cell.number_format = DATE_FMT
                except ValueError:
                    pass
            if header in URL_COLUMNS and isinstance(cell.value, str) and cell.value.startswith("http"):
                cell.hyperlink = cell.value
                cell.font = Font(color="0563C1", underline="single")

    if rows:
        apply_table(ws, title.replace(" ", "").replace("/", "_"), len(headers), len(rows))
        if highlight_score_col and highlight_score_col in headers:
            col_idx = headers.index(highlight_score_col) + 1
            col_letter = get_column_letter(col_idx)
            ws.conditional_formatting.add(
                f"{col_letter}2:{col_letter}{len(rows) + 1}",
                CellIsRule(operator="greaterThanOrEqual", formula=["90"], fill=TOP_MATCH_FILL),
            )
    ws.auto_filter.ref = ws.dimensions
    autosize(ws, headers)
    return ws


def build_top_matches(jobs):
    top = [j for j in jobs if j.get("category") == "top_match"]
    top.sort(key=lambda j: j.get("match_score", 0), reverse=True)
    rows = []
    for i, j in enumerate(top, start=1):
        rows.append({
            "Rank": i,
            "Match Score": j.get("match_score", "Not specified"),
            "Job Title": _get(j, "job_title"),
            "Company": _get(j, "company"),
            "Job Type": _get(j, "job_type"),
            "Remote/Hybrid": _get(j, "work_mode"),
            "Location": _get(j, "location"),
            "Distance (miles)": _get(j, "distance_miles"),
            "Salary Min": j.get("salary_min"),
            "Salary Max": j.get("salary_max"),
            "Salary Period": _get(j, "salary_period"),
            "Hourly Rate": j.get("hourly_rate"),
            "Salary Status": _get(j, "salary_status"),
            "Experience Required": _get(j, "experience_required"),
            "Job Posted Date": _get(j, "posted_date"),
            "Job Age Days": j.get("job_age_days", "Not verified"),
            "Primary Job URL": _get(j, "primary_url"),
            "Source Platforms": ", ".join(j.get("source_platforms", [])) or "Not specified",
            "Job ID": _get(j, "job_id"),
            "Detected ATS": _get(j, "detected_ats", "Unconfirmed"),
            "Direct Apply URL": _get(j, "direct_apply_url", ""),
            "Key Skills": ", ".join(j.get("key_skills", [])) or "Not specified",
            "AI/ML Focus": _get(j, "ai_ml_focus"),
            "Match Reason": _get(j, "match_reason"),
        })
    return rows


MATCH_STATUS_LABELS = {
    "top_match": "Top Match",
    "qualified": "Qualified",
    "salary_undisclosed": "Salary Not Disclosed",
    "date_unverified": "Date Unverified",
    "excluded": "Excluded",
}


def build_all_matches(jobs):
    all_qualified = list(jobs)
    all_qualified.sort(key=lambda j: j.get("match_score", 0) if isinstance(j.get("match_score"), (int, float)) else -1, reverse=True)
    out = []
    for i, j in enumerate(all_qualified, start=1):
        out.append({
            "Rank": i,
            "Match Score": j.get("match_score", "Not specified"),
            "Match Status": MATCH_STATUS_LABELS.get(j.get("category"), j.get("category", "Not specified")),
            "Job Title": _get(j, "job_title"),
            "Company": _get(j, "company"),
            "Job Type": _get(j, "job_type"),
            "Remote/Hybrid": _get(j, "work_mode"),
            "Location": _get(j, "location"),
            "Distance (miles)": _get(j, "distance_miles"),
            "Salary Min": j.get("salary_min"),
            "Salary Max": j.get("salary_max"),
            "Salary Period": _get(j, "salary_period"),
            "Hourly Rate": j.get("hourly_rate"),
            "Salary Status": _get(j, "salary_status"),
            "Experience Required": _get(j, "experience_required"),
            "Job Posted Date": _get(j, "posted_date"),
            "Job Age Days": j.get("job_age_days", "Not verified"),
            "Primary Job URL": _get(j, "primary_url"),
            "Source Platforms": ", ".join(j.get("source_platforms", [])) or "Not specified",
            "Job ID": _get(j, "job_id"),
            "Detected ATS": _get(j, "detected_ats", "Unconfirmed"),
            "Direct Apply URL": _get(j, "direct_apply_url", ""),
            "Key Skills": ", ".join(j.get("key_skills", [])) or "Not specified",
            "AI/ML Focus": _get(j, "ai_ml_focus"),
            "Match Reason": _get(j, "match_reason"),
            "Failed Filter": _get(j, "failed_filter", ""),
            "Exclusion Reason": _get(j, "exclusion_reason", ""),
        })
    return out


def build_salary_undisclosed(jobs):
    rows = []
    for j in jobs:
        if j.get("category") != "salary_undisclosed":
            continue
        rows.append({
            "Job Title": _get(j, "job_title"),
            "Company": _get(j, "company"),
            "Location": _get(j, "location"),
            "Remote/Hybrid": _get(j, "work_mode"),
            "Experience Required": _get(j, "experience_required"),
            "Posted Date": _get(j, "posted_date"),
            "Job Age": j.get("job_age_days", "Not verified"),
            "Primary URL": _get(j, "primary_url"),
            "Source": ", ".join(j.get("source_platforms", [])) or "Not specified",
            "Detected ATS": _get(j, "detected_ats", "Unconfirmed"),
            "Direct Apply URL": _get(j, "direct_apply_url", ""),
            "Key Skills": ", ".join(j.get("key_skills", [])) or "Not specified",
            "Match Score": j.get("match_score", "Not specified"),
            "Reason Salary Not Verified": _get(j, "exclusion_reason", "Compensation not disclosed on listing."),
        })
    rows.sort(key=lambda r: r.get("Match Score") if isinstance(r.get("Match Score"), (int, float)) else 0, reverse=True)
    return rows


def build_date_unverified(jobs):
    rows = []
    for j in jobs:
        if j.get("category") != "date_unverified":
            continue
        rows.append({
            "Job Title": _get(j, "job_title"),
            "Company": _get(j, "company"),
            "Location": _get(j, "location"),
            "Remote/Hybrid": _get(j, "work_mode"),
            "Salary": _get(j, "salary_display", "Not specified"),
            "Experience": _get(j, "experience_required"),
            "URL": _get(j, "primary_url"),
            "Source": ", ".join(j.get("source_platforms", [])) or "Not specified",
            "Reason Date Could Not Be Verified": _get(j, "exclusion_reason", "Posting date not shown or ambiguous."),
        })
    return rows


def build_excluded(jobs):
    rows = []
    for j in jobs:
        if j.get("category") != "excluded":
            continue
        rows.append({
            "Job Title": _get(j, "job_title"),
            "Company": _get(j, "company"),
            "Location": _get(j, "location"),
            "Salary": _get(j, "salary_display", "Not specified"),
            "Experience": _get(j, "experience_required"),
            "Posted Date": _get(j, "posted_date"),
            "URL": _get(j, "primary_url"),
            "Source": ", ".join(j.get("source_platforms", [])) or "Not specified",
            "Failed Filter": _get(j, "failed_filter"),
            "Reason": _get(j, "exclusion_reason"),
        })
    return rows


def write_summary(wb, summary, source_status):
    ws = wb.create_sheet("Search Summary")
    ws.append(["Metric", "Value"])
    style_header(ws, 2)
    for key in SUMMARY_ROWS:
        ws.append([key, summary.get(key, "Not specified")])
    ws.append([])
    row = ws.max_row + 1
    ws.cell(row=row, column=1, value="Source Status").font = Font(bold=True)
    row += 1
    ws.cell(row=row, column=1, value="Source").font = Font(bold=True)
    ws.cell(row=row, column=2, value="Status").font = Font(bold=True)
    ws.cell(row=row, column=3, value="Listings Found").font = Font(bold=True)
    for s in source_status:
        row += 1
        ws.cell(row=row, column=1, value=s.get("source", "Not specified"))
        ws.cell(row=row, column=2, value=s.get("status", "Not specified"))
        ws.cell(row=row, column=3, value=s.get("listings_found", "Not specified"))
    ws.column_dimensions["A"].width = 32
    ws.column_dimensions["B"].width = 45
    ws.column_dimensions["C"].width = 16
    for r in ws.iter_rows(min_row=2):
        for cell in r:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    return ws


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Path to the jobs JSON data file")
    parser.add_argument("--output", required=True, help="Path to write the .xlsx file")
    args = parser.parse_args()

    with open(args.input, "r", encoding="utf-8") as f:
        data = json.load(f)

    jobs = data.get("jobs", [])
    summary = data.get("summary", {})
    source_status = data.get("source_status", [])

    wb = Workbook()
    wb.remove(wb.active)

    write_sheet(wb, "Top Matches", TOP_MATCHES_COLS, build_top_matches(jobs),
                {}, hyperlink_cols=["Primary Job URL"], highlight_score_col="Match Score")
    write_sheet(wb, "All Matches", ALL_MATCHES_COLS, build_all_matches(jobs),
                {}, hyperlink_cols=["Primary Job URL"], highlight_score_col="Match Score")
    write_sheet(wb, "Salary Not Disclosed", SALARY_UNDISCLOSED_COLS, build_salary_undisclosed(jobs),
                {}, hyperlink_cols=["Primary URL"])
    write_sheet(wb, "Date Unverified", DATE_UNVERIFIED_COLS, build_date_unverified(jobs),
                {}, hyperlink_cols=["URL"])
    write_sheet(wb, "Excluded / Near Matches", EXCLUDED_COLS, build_excluded(jobs),
                {}, hyperlink_cols=["URL"])
    write_summary(wb, summary, source_status)
    wb.active = 0

    wb.save(args.output)
    print(f"Wrote {args.output}")
    print(f"  Top Matches: {len(build_top_matches(jobs))}")
    print(f"  All Matches: {len(build_all_matches(jobs))}")
    print(f"  Salary Not Disclosed: {len(build_salary_undisclosed(jobs))}")
    print(f"  Date Unverified: {len(build_date_unverified(jobs))}")
    print(f"  Excluded / Near Matches: {len(build_excluded(jobs))}")


if __name__ == "__main__":
    sys.exit(main())
