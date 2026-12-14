// Set ALL select dropdowns on the current Workday step in one browser_evaluate.
// Edit ANSWERS: [regex-string matched against the field LABEL, regex-string matched against the OPTION text].
// Handles zero-width characters and ignores 'Select One'. Returns what was set / missed so ONE call replaces per-dropdown loops.
async () => {
  const ANSWERS = [
    // ['sponsorship', '^no'], ['authorized to work|eligible to work', '^yes'],
  ];
  const clean = s => (s || '').replace(/[​-‍﻿]/g, '').replace(/\s+/g, ' ').trim();
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const out = [];
  for (const f of document.querySelectorAll('[data-automation-id^="formField-"]')) {
    const label = clean(f.querySelector('label')?.textContent);
    const hit = ANSWERS.find(([q]) => new RegExp(q, 'i').test(label));
    const btn = f.querySelector('button[aria-haspopup="listbox"]');
    if (!hit || !btn) continue;
    btn.scrollIntoView({ block: 'center' }); btn.click(); await wait(350);
    const opts = [...document.querySelectorAll('[role=listbox] [role=option], ul[role=listbox] li')].filter(o => !/^select one$/i.test(clean(o.textContent)));
    const o = opts.find(o => new RegExp(hit[1], 'i').test(clean(o.textContent)));
    if (o) { o.click(); await wait(250); out.push({ label: label.slice(0, 50), set: clean(btn.textContent) }); }
    else { out.push({ label: label.slice(0, 50), missed: opts.slice(0, 6).map(o => clean(o.textContent)) }); document.body.click(); }
  }
  return out;
}
