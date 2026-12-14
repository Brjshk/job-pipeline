// Read-only. Pass the whole file body as the `function` arg of browser_evaluate.
// Replaces a full browser_snapshot on a Workday step: returns step name, every
// field (label, kind, value, required, error) and the nav buttons in ~1-2KB.
() => {
  const txt = e => (e && e.textContent || '').replace(/\s+/g, ' ').trim();
  const step = txt(document.querySelector('[data-automation-id="progressBarActiveStep"], [aria-current="step"]'));
  const fields = [...document.querySelectorAll('[data-automation-id^="formField-"]')].map(f => {
    const id = f.getAttribute('data-automation-id').replace('formField-', '');
    const label = txt(f.querySelector('label')) || id;
    const inp = f.querySelector('input:not([type=hidden]), textarea, select');
    const btn = f.querySelector('button[aria-haspopup="listbox"]');
    const chips = [...f.querySelectorAll('[data-automation-id="selectedItem"], [data-automation-id="menuItem"]')].map(txt);
    let value = btn ? txt(btn) : inp ? (inp.type === 'checkbox' || inp.type === 'radio' ? String(inp.checked) : inp.value) : '';
    if (chips.length) value = chips.join(' | ');
    const err = txt(f.querySelector('[data-automation-id="errorMessage"], [role=alert]'));
    return { id, label: label.slice(0, 80), kind: btn ? 'select' : inp ? inp.type || inp.tagName.toLowerCase() : 'other',
             value: String(value).slice(0, 80), required: /\*|required/i.test(label) || f.querySelector('[aria-required=true]') !== null, err };
  });
  const nav = [...document.querySelectorAll('button[data-automation-id]')].map(b => b.getAttribute('data-automation-id'))
    .filter(x => /bottom-navigation|pageFooter|Next|Save|Continue|Submit|Back/i.test(x));
  const banner = txt(document.querySelector('[data-automation-id="errorBanner"], [aria-label*="Errors Found" i]'));
  return { url: location.pathname, step, banner, fields, nav };
}
