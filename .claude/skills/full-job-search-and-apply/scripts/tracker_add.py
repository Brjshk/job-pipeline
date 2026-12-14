"""Append rows to the dated tracker, one sheet per status group + All Applications.
Usage: python tracker_add.py <rows.json> [date]   rows.json = list of dicts keyed by COLS.
Creates output/<date>/applications_<date>.xlsx if missing. Summary sheet counts are formulas-free, rebuilt each call."""
import sys, json, datetime, os, openpyxl
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "scripts"))
import workspace as W  # noqa: E402
from openpyxl.styles import Font, PatternFill, Alignment
D = W.day_dir(sys.argv[2] if len(sys.argv) > 2 else None)
COLS = ['Batch','Company','Position','Resume Used','Fit Score','ATS Score','Status','Submission Evidence','Date','Notes','Job URL']
GROUPS = ['Submitted','Waiting for User','Skipped','Already Applied - Closed','Ineligible','Blocked - Technical']
def grp(s):
    s = s or ''
    if s == 'Submitted' or s.startswith('Submission Unverified'): return 'Submitted'
    if s == 'Ineligible': return 'Ineligible'
    if s.startswith('Skipped'): return 'Skipped'
    if s.startswith('Waiting') or s.startswith('Blocked - hCaptcha') or 'needs user' in s.lower(): return 'Waiting for User'
    if s.startswith('Blocked'): return 'Blocked - Technical'
    return 'Already Applied - Closed'
def mk(wb, name):
    ws = wb.create_sheet(name); ws.append(COLS)
    for c in ws[1]:
        c.font = Font(bold=True, color='FFFFFF'); c.fill = PatternFill('solid', fgColor='1F4E78'); c.alignment = Alignment(wrap_text=True)
    for k, w in zip('ABCDEFGHIJK', [7,24,40,44,10,10,22,40,12,60,50]): ws.column_dimensions[k].width = w
    ws.freeze_panes = 'A2'; return ws
def main():
    date = sys.argv[2] if len(sys.argv) > 2 else datetime.date.today().isoformat()
    f = os.path.join(D, f'applications_{date}.xlsx')
    if os.path.exists(f): wb = openpyxl.load_workbook(f)
    else:
        wb = openpyxl.Workbook(); wb.active.title = 'Summary'
        for n in ['All Applications'] + GROUPS: mk(wb, n)
    for n in ['All Applications'] + GROUPS:
        if n not in wb.sheetnames: mk(wb, n)
    def hdr(ws):
        return [c.value for c in ws[1]] if ws.max_row >= 1 and ws[1][0].value else COLS
    for r in json.load(open(sys.argv[1], encoding='utf-8')):
        for n in ('All Applications', grp(r.get('Status'))):
            ws = wb[n]; ws.append([r.get(c) for c in hdr(ws)])
    for n in ['All Applications'] + GROUPS:
        ws = wb[n]; ws.auto_filter.ref = ws.dimensions
    s = wb['Summary']
    notes = [(r[0].value, r[1].value) for r in s.iter_rows(min_row=1) if r[0].value and str(r[0].value).startswith('Batch')]
    s.delete_rows(1, s.max_row)
    s.append([f'Run {date}', 'Counts by status sheet']); 
    for g in GROUPS: s.append([g, wb[g].max_row - 1])
    s.append(['Total', wb['All Applications'].max_row - 1])
    for n in notes: s.append(list(n))
    s.column_dimensions['A'].width = 28; s.column_dimensions['B'].width = 80
    wb.move_sheet('Summary', offset=-wb.index(wb['Summary']))
    wb.save(f)
    W.log('Apply', ', '.join(f'{wb[g].max_row - 1} {g.lower()}' for g in GROUPS if wb[g].max_row > 1) or 'no rows', day=date)
    print('saved', f, {g: wb[g].max_row - 1 for g in GROUPS})
if __name__ == '__main__': main()
