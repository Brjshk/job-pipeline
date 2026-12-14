// Application-form helpers for the apply agent. Installs window.__ats = { dump, fill, result } in a page.
// Loaded into every page by the Playwright MCP --init-script flag (see .mcp.json). Without that, pass this whole file
// inside one browser_evaluate:  () => { <file>; return window.__ats.dump(); }
// dump()   read-only: every field, plus anything that must stop the application
// fill()   fills text, selects, checkboxes, radios, comboboxes and Yes/No buttons in ONE call and re-checks them
// result() after Submit: waits for confirmation / error / human check
(() => {
  if (window.__ats) return;
  const T = (s, n = 140) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const seen = el => { const r = el.getBoundingClientRect(), c = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && r.right > 0 && c.visibility !== 'hidden' && c.display !== 'none'; };
  const byIds = ids => (ids || '').split(' ').map(i => document.getElementById(i)?.textContent || '').join(' ').trim();
  const text = node => { if (!node) return ''; const c = node.cloneNode(true);
    c.querySelectorAll('select,option,textarea,script,style,ul,input').forEach(e => e.remove()); return c.textContent.trim(); };
  const near = el => text(el.closest('.application-question,[class*=question],[class*=Question],[class*=fieldEntry],fieldset')
    ?.querySelector('.application-label,[class*=label],[class*=Label],legend,label'));
  const label = el => T(byIds(el.getAttribute('aria-labelledby')) || text(el.labels?.[0]) || el.getAttribute('aria-label') ||
    near(el) || text(el.closest('div')?.querySelector('label,legend')) || el.placeholder || el.name || el.id);
  const sel = el => {
    if (el.id) return `[id="${el.id}"]`;
    if (el.name) return `[name="${el.name}"]${el.type === 'radio' ? `[value="${el.value}"]` : ''}`;
    const box = el.parentElement?.closest('[id]');  // custom dropdowns often have no id of their own
    return box && box !== document.body ? `[id="${box.id}"] ${el.tagName.toLowerCase()}` : el.tagName.toLowerCase();
  };
  const chosen = el => { for (let n = el.parentElement, i = 0; n && i < 5; n = n.parentElement, i++) {
    if (n.querySelectorAll('[role=combobox]').length > 1) break;
    const v = n.querySelector('[class*=single-value],[class*=singleValue],[class*=multi-value]');
    if (v) return v.textContent; } return el.value; };
  // real, user-facing fields only (react-select keeps hidden helper inputs next to each dropdown)
  const usable = el => !['hidden', 'submit', 'button', 'search', 'image', 'reset'].includes(el.type) &&
    !/^g-recaptcha|^h-captcha|cf-turnstile/.test(el.name || '') && (['radio', 'checkbox', 'file'].includes(el.type) ||
    (seen(el) && el.getAttribute('aria-hidden') !== 'true' && !(el.tabIndex === -1 && !el.getAttribute('role'))));
  // ------------------------------------------------------------------ read the form
  const dump = () => {
  const yesNo = [...document.querySelectorAll('button')].filter(b => /^(yes|no)$/i.test(b.textContent.trim()) && seen(b));
  const groups = new Set(yesNo.map(b => b.parentElement));
  const fields = [...document.querySelectorAll('input,select,textarea,[role=combobox]')]
    .filter(el => !(el.type === 'checkbox' && groups.has(el.parentElement)))  // hidden state behind Yes/No buttons
    .filter(usable)
    .map(el => {
      const f = { sel: sel(el), label: label(el), type: el.getAttribute('role') === 'combobox' ? 'combobox' : el.type || el.tagName.toLowerCase() };
      if (el.required || el.getAttribute('aria-required') === 'true' || /[*✱]|\(required\)/i.test(f.label)) f.req = 1;
      if (el.type === 'checkbox' || el.type === 'radio') {
        f.checked = el.checked;
        const q = T(text(el.closest('fieldset')?.querySelector('legend,label')) || near(el), 160);
        if (q && q !== f.label) f.question = q;
      } else if (el.type === 'file') f.value = [...el.files].map(x => x.name).join(',');
      else if (f.type === 'combobox') f.value = T(chosen(el), 60);
      else if (el.tagName === 'SELECT') {
        f.value = T(el.selectedOptions[0]?.textContent, 60);
        f.options = [...el.options].slice(0, 12).map(o => T(o.textContent, 40));
        if (el.options.length > 12) f.options.push(`+${el.options.length - 12}`);
      } else f.value = T(el.value, 60);
      return f;
    });
  // button-style Yes/No questions (Ashby and similar)
  groups.forEach(g => {
    const on = [...g.querySelectorAll('button')].find(b => b.getAttribute('aria-pressed') === 'true' || /active|selected/i.test(b.className));
    fields.push({ type: 'yes/no buttons', label: T((g.closest('[class*=field],[class*=Field],fieldset') || g.parentElement)?.querySelector('label,legend')?.textContent, 200), value: on ? on.textContent.trim() : '' });
  });
  const body = document.body.innerText || '';
  const clone = document.body.cloneNode(true);
  clone.querySelectorAll('script,style,noscript,template').forEach(e => e.remove());
  const all = clone.textContent || '';
  const lines = body.split('\n').filter(l => l.length < 400);
  const labels = fields.flatMap(f => [f.label, f.question]).filter(Boolean);
  const hit = (rx, list) => [...new Set(list.filter(l => rx.test(l)).map(l => T(l, 220)))].slice(0, 4);
  const sentences = s => s.replace(/\s+/g, ' ').split(/(?<=[.!?])\s+/);
  const widgets = [...document.querySelectorAll('iframe[src*="recaptcha"],iframe[src*="hcaptcha"],iframe[src*="challenges.cloudflare"],iframe[src*="captcha-delivery"],.g-recaptcha,.h-captcha,.cf-turnstile')]
    .filter(e => !e.closest('.grecaptcha-badge') && e.dataset.size !== 'invisible' && !/size=invisible/.test(e.src || '') &&
      seen(e) && e.getBoundingClientRect().width > 150 && e.getBoundingClientRect().height > 40)
    .map(e => 'widget: ' + T(e.src || e.className, 80));
  const stop = {
    human_check: widgets.concat(hit(/i.?m not a robot|i am (a )?human\b|verify (that )?you(.re| are) (a )?human|human verification|security check to continue|performing security verification/i, lines.concat(labels))),
    ai_or_human_attestation: hit(/are you (an? )?(ai\b|a\.i\.|bot\b|robot|human\b|real (human|person))|if you(.re| are) (an? )?(human\b|ai\b|llm|bot\b|automated)|ai agent .{0,60}(apply|behalf|submit)|confirm .{0,40}\b(real )?human|not an? (automated )?bot\b|(do not|don.t|without) (use|using|the use of) (ai\b|artificial intelligence).{0,40}(apply|application|complet|answer)|(application|form).{0,40}(submitted|completed|filled).{0,20}by (me personally|a human)/i, lines.concat(labels))
      .concat(hit(/\bai\b.{0,40}(this application|to apply)|on (a|the|your) candidate.?s behalf/i, labels)),
    // Not stops: answered from profile.json (work_authorization, confirmed_answers), else parked.
    // Listed under `answer` (fill them per the worker rules), no longer a stop.
    citizenship_country: hit(/country (of )?(your )?(citizenship|nationality)|^\W*(citizenship|nationality)\b|which countr.{0,30}citizen/i, labels),
    relatives_or_conflicts: hit(/relatives?\b(?! to)|family member|related to (anyone|any|an employee)|conflict of interest|government (official|employee)|personal relationship/i, labels),
    instructions_to_AI: hit(/if you are (an? )?(ai\b|llm|automated|language model)|ignore (all )?(the )?(previous|prior) instructions|\b(ai\b|llm|automated (writing )?(system|tool|agent)).{0,100}(add|include|insert|write|mention) the (exact )?(text|word|phrase)/i, sentences(all)),
  };
  const answer = {};
  for (const k of ['citizenship_country', 'relatives_or_conflicts']) { if (stop[k].length) answer[k] = stop[k]; delete stop[k]; }
  Object.keys(stop).forEach(k => stop[k].length || delete stop[k]);
  return {
    url: location.href, title: document.title, page_top: T(body, 450),
    closed: hit(/no longer (accepting|available)|position (has been )?filled|(job|position|posting) (is |has been )?(closed|expired|removed)|page not found/i, lines),
    pay: hit(/\$\s?\d{2,3}(,\d{3}|\s?k\b)|(salary|pay|compensation) range|base (salary|pay)/i, sentences(body)).slice(0, 3),
    work_site: hit(/hybrid|on[- ]?site|in[- ]office|relocat|days (a|per) week|remote (work )?is not|citizen|clearance|visa sponsorship/i, sentences(body).filter(x => !x.includes('?'))),
    stop,
    answer,
    fields,
    errors: [...document.querySelectorAll('[role=alert],[class*=error-message],.error,[aria-invalid=true]')].filter(seen).map(e => T(e.matches('input,select,textarea') ? 'invalid: ' + label(e) : e.textContent, 160)).filter(Boolean).slice(0, 6),
    file_text: hit(/attached|\.(pdf|docx?)\b/i, lines),
    buttons: [...document.querySelectorAll('button,input[type=submit],a[role=button]')].filter(seen).map(b => T(b.textContent || b.value, 40)).filter(Boolean).slice(0, 14),
  };
  };

  // ------------------------------------------------------------------ fill many fields in one call
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const N = s => (s || '').toLowerCase().replace(/[*✱]|\(required\)/g, '').replace(/\s+/g, ' ').trim();
  const HUMAN_ONLY = /not a robot|i am (a )?human|verify .{0,20}human|human verification|are you (an? )?(ai\b|bot\b|robot|human\b)|if you(.re| are) (an? )?(human|ai\b|llm|bot|automated)|ai agent.{0,40}(apply|behalf|submit|fill|complet)|on (a|the|your) candidate.?s behalf\b/i;
  const fire = (el, type, C = Event, extra = {}) => el.dispatchEvent(new C(type, { bubbles: true, cancelable: true, ...extra }));
  const press = el => { ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach(t => fire(el, t, MouseEvent, { button: 0 })); el.click(); };
  const setValue = (el, v) => {
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement : el.tagName === 'SELECT' ? HTMLSelectElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, v);
    fire(el, 'input'); fire(el, 'change');
  };
  // best matches only: exact, else starts-with, else contains
  const best = (items, key, text) => {
    const k = N(key);
    const words = k.split(/[^a-z0-9+#]+/).filter(w => w.length > 2);  // last resort: every word, any order
    for (const test of [t => t === k, t => t.startsWith(k), t => t.includes(k),
      t => words.length > 1 && words.every(w => t.includes(w))]) {
      const m = items.filter(i => test(N(text(i))));
      if (m.length) return m;
    }
    return [];
  };

  async function pickCombo(el, want) {
    const control = el.closest('[class*=control]') || el.parentElement;
    el.focus(); press(control === el.parentElement ? el : control); fire(el, 'focus', FocusEvent);
    const options = () => {
      const list = document.getElementById(el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '');
      const all = [...(list || document).querySelectorAll('[role=option],[class*=select__option]')];
      return all.filter(seen);
    };
    let found = [], opts = [];
    for (const query of ['', want.slice(0, 30), want.split(/[ ,(]/)[0]]) {
      if (query) setValue(el, query);
      for (let i = 0; i < 12; i++) {
        await sleep(120);
        opts = options();
        found = best(opts, want, o => o.textContent);
        if (found.length) break;
      }
      if (found.length) break;
    }
    const exact = found.filter(o => N(o.textContent) === N(want));
    if (!found.length || (found.length > 1 && !exact.length)) {
      setValue(el, ''); await sleep(250);
      const shown = options().slice(0, 14).map(o => T(o.textContent, 60));
      fire(el, 'keydown', KeyboardEvent, { key: 'Escape' }); el.blur();
      return { why: found.length ? 'ambiguous option' : 'option not found', options: shown };
    }
    press(exact[0] || found[0]);
    await sleep(150); el.blur();
    return null;
  }

  /** answers: [[label text or CSS selector, value], ...]. value: string, true/false for a checkbox,
      or the option text for selects, radios, comboboxes and Yes/No buttons. Files and Submit are never handled. */
  async function fill(answers) {
    const failed = [], applied = [], boxes = [];
    const index = () => {
      const els = [...document.querySelectorAll('input,select,textarea,[role=combobox]')]
        .filter(e => usable(e) && e.type !== 'file');
      const groups = [...new Set([...document.querySelectorAll('button')]
        .filter(b => /^(yes|no)$/i.test(b.textContent.trim()) && seen(b)).map(b => b.parentElement))];
      const items = els.filter(e => !(e.type === 'checkbox' && groups.includes(e.parentElement))).map(e => {
        const own = label(e);
        const q = /radio|checkbox/.test(e.type) ? T(text(e.closest('fieldset')?.querySelector('legend,label')) || near(e), 200) : '';
        return { el: e, label: own, q: q !== own ? q : '' };
      });
      groups.forEach(g => items.push({ group: g, label: T(text((g.closest('[class*=field],[class*=Field],fieldset') || g.parentElement)?.querySelector('label,legend')), 220), q: '' }));
      return items;
    };
    const apply = async ([key, value]) => {
      const items = index();
      let m = /^[\[#.]/.test(key) ? [...document.querySelectorAll(key)].map(el => items.find(i => i.el === el) || { el, label: label(el), q: '' }) : best(items, key, i => i.label);
      let radioAnswer = null;
      if (typeof value === 'string') {  // radio / multi-checkbox question: key = question, value = option
        const byQ = best(items.filter(i => i.q), key, i => i.q);
        if (byQ.length && (!m.length || N(m[0].label) !== N(key))) {
          radioAnswer = best(byQ, value, i => i.label)[0];
          if (!radioAnswer) return { why: 'option not found', options: byQ.slice(0, 10).map(i => i.label) };
        }
      }
      if (radioAnswer) { if (HUMAN_ONLY.test(radioAnswer.q)) return { why: 'human-only: park' }; if (!radioAnswer.el.checked) press(radioAnswer.el); return null; }
      if (!m.length) return { why: 'no field matches', options: items.map(i => T(i.q || i.label, 60)).slice(0, 25) };
      if (m.length > 1 && !m.every(i => i.el && i.el.type === 'radio')) return { why: 'ambiguous label', options: m.slice(0, 6).map(i => i.label) };
      const it = m[0], el = it.el;
      if (HUMAN_ONLY.test(it.label) || HUMAN_ONLY.test(it.q)) return { why: 'human-only: park' };
      if (it.group) {
        const b = [...it.group.querySelectorAll('button')].find(x => N(x.textContent) === N(String(value)));
        if (!b) return { why: 'no such button' };
        press(b); return null;
      }
      if (el.getAttribute('role') === 'combobox') return pickCombo(el, String(value));
      if (el.type === 'checkbox') {
        if (el.checked !== (value === true || value === 'true' || value === 'Yes')) el.click();
        boxes.push([T(it.label, 70), el]); return null;
      }
      if (el.type === 'radio') {
        const r = best(m, String(value), i => i.el.value)[0];
        if (!r) return { why: 'option not found' };
        press(r.el); return null;
      }
      if (el.tagName === 'SELECT') {
        const o = best([...el.options], String(value), x => x.textContent)[0];
        if (!o) return { why: 'option not found', options: [...el.options].slice(0, 12).map(x => T(x.textContent, 40)) };
        setValue(el, o.value); return null;
      }
      el.focus(); setValue(el, String(value)); fire(el, 'blur', FocusEvent); el.blur();
      const same = el.type === 'tel' ? el.value.replace(/\D/g, '').endsWith(String(value).replace(/\D/g, '')) : el.value === String(value);
      if (!same) return { why: 'value not accepted', got: el.value };
      applied.push([el, el.value, key]);
      return null;
    };
    for (const a of answers) {
      let r;
      try { r = await apply(a); } catch (e) { r = { why: String(e).slice(0, 120) }; }
      if (r) failed.push({ field: a[0], ...r });
    }
    // resume parsers and autofill often rewrite text fields a moment later: put our values back once
    await sleep(900);
    const rewritten = [];
    for (const [el, v, key] of applied) if (el.isConnected && el.value !== v) { rewritten.push({ field: key, was: el.value.slice(0, 60) }); setValue(el, v); }
    const d = dump();
    return {
      filled: answers.length - failed.length, failed, rewritten_then_fixed: rewritten, stop: d.stop, errors: d.errors,
      checkboxes: boxes.map(([l, el]) => [l, el.checked]),
      values: d.fields.map(f => [T(f.question ? `${f.question} > ${f.label}` : f.label, 70), f.type === 'checkbox' || f.type === 'radio' ? f.checked : f.value, f.req ? 1 : 0])
        .filter(([, v, req]) => v !== false || req),
    };
  }

  /** After clicking Submit: wait for a confirmation, an error or a new human check. */
  async function result(ms = 15000) {
    const start = location.href, until = Date.now() + ms;
    let d;
    while (Date.now() < until) {
      await sleep(400);
      const body = document.body.innerText || '';
      const ok = body.match(/[^\n]{0,80}(thank(s| you) for (applying|your (application|interest))|application (has been |was )?(successfully )?(submitted|received|sent)|we.ve received your application)[^\n]{0,160}/i);
      if (ok) return { state: 'confirmed', evidence: T(ok[0], 220), url: location.href };
      d = dump();
      if (d.stop.human_check) return { state: 'human_check', evidence: d.stop.human_check, url: location.href };
      if (d.errors.length) return { state: 'error', evidence: d.errors, url: location.href };
    }
    return { state: 'unclear', url: location.href, url_changed: location.href !== start, text: T(document.body.innerText, 300) };
  }

  /** Greenhouse autofill bugs, one call right before Submit. want = { first, last, resume, country }.
      Fixes a duplicated first/last name in place; REPORTS (never guesses) a stale resume file and a blank phone country.
      Returns { ok, fixed: [...], problems: [...] }; ok only when problems is empty. */
  function ghCheck(want = {}) {
    const fixed = [], problems = [];
    const dup = s => { const t = (s || '').trim(); const h = t.length / 2;
      return t.length > 1 && t.length % 2 === 0 && t.slice(0, h) === t.slice(h) ? t.slice(0, h) : null; };
    for (const [id, expect] of [['first_name', want.first], ['last_name', want.last]]) {
      const el = document.querySelector(`#${id},#gh-${id},[id="gh--${id}"]`);
      if (!el) continue;
      const v = el.value.trim();
      const single = dup(v) || (expect && v !== expect && v.startsWith(expect + expect) ? expect : null);
      if (single) { setValue(el, single); fixed.push(`${id}: "${v}" -> "${single}"`); }
      else if (expect && el.value.trim() !== expect) problems.push(`${id} is "${v}", expected "${expect}"`);
    }
    if (want.resume) {
      const shown = [...document.querySelectorAll('[class*=file],[class*=resume],[id*=resume]')].map(e => e.textContent).join(' ');
      const name = want.resume.replace(/^.*[\\/]/, '');
      if (!shown.includes(name)) problems.push(`resume filename "${name}" not shown (stale file attached or upload failed)`);
    }
    const phone = document.querySelector('input[type=tel]');
    if (phone) {
      // job-boards.greenhouse.io renders the country as a react-select (#country, value in .select__single-value)
      // beside an intl-tel-input (.iti, selected country in its title/dial code). Check all of them, scoped to the phone block.
      const box = phone.closest('.text-input-wrapper,[class*=phone],.field') || phone.parentElement;
      const scope = box?.parentElement || box;
      const shown = [
        document.querySelector('#country')?.closest('.select__container,.select')?.querySelector('[class*=single-value]')?.textContent,
        scope?.querySelector('.phone-input__country [class*=single-value]')?.textContent,
        scope?.querySelector('[class*=selected-country],[class*=selected-flag]')?.getAttribute('title'),
        scope?.querySelector('[class*=selected-dial-code]')?.textContent,
      ].map(x => (x || '').trim()).find(x => x && !/^(select|choose|none)/i.test(x));  // "Select country" = still blank
      if (!shown) problems.push('phone country is blank: set it to ' + (want.country || 'United States'));
    }
    return { ok: !problems.length, fixed, problems };
  }

  Object.defineProperty(window, '__ats', { value: Object.freeze({ dump, fill, result, ghCheck }), enumerable: false });
})();
