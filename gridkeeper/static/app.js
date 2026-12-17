// Shared behaviours: CSRF, autosave, auto-submit, drag & drop, confirm, lightbox, scroll keeping, toast.
(() => {
  const KEY = 'scroll:' + location.pathname;
  const CSRF = document.querySelector('meta[name=csrf-token]')?.content || '';

  window.toast = (msg, err) => {
    const t = document.getElementById('toast');
    // an open modal dialog sits above the page: show the toast inside it so it isn't hidden behind the backdrop
    const host = document.querySelector('dialog[open]') || document.body;
    if (t.parentNode !== host) host.append(t);
    t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
    clearTimeout(t._h); t._h = setTimeout(() => t.className = '', err ? 4000 : 1800);
  };

  // CSRF: every POSTing form gets the token; same-origin fetches send it as a header.
  const addToken = f => {
    if (f.querySelector('input[name=csrf_token]')) return;
    const i = document.createElement('input');
    i.type = 'hidden'; i.name = 'csrf_token'; i.value = CSRF; f.prepend(i);
  };
  document.querySelectorAll('form').forEach(f => {
    if ((f.getAttribute('method') || '').toLowerCase() === 'post' || f.dataset.autosave) addToken(f);  // not f.method: a field named "method" hides it
  });
  const _fetch = window.fetch.bind(window);
  window.fetch = (url, opts = {}) => {
    const headers = new Headers(opts.headers || {});
    headers.set('X-Requested-With', 'fetch');
    if (CSRF) headers.set('X-CSRF-Token', CSRF);
    return _fetch(url, {...opts, headers});
  };

  // Animations stay off when the computer asks for reduced motion or the person turned them off in Settings.
  const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches
    || document.documentElement.dataset.motion === 'reduce';
  window.gkCalm = calm;

  // Settings: the theme changes at once (the new one spreading out from the chosen option) and is remembered.
  document.querySelectorAll('.theme-form').forEach(f => f.addEventListener('change', async e => {
    if (e.target.name !== 'theme') return;
    const root = document.documentElement, theme = e.target.value, prev = root.dataset.theme || 'system';
    const apply = t => { if (t === 'system') delete root.dataset.theme; else root.dataset.theme = t; };
    if (document.startViewTransition && !calm()) {
      const b = e.target.closest('label').getBoundingClientRect(), x = b.left + b.width / 2, y = b.top + b.height / 2;
      const r = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
      root.classList.add('theme-vt');
      const t = document.startViewTransition(() => apply(theme));
      t.ready.then(() => root.animate({clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${r}px at ${x}px ${y}px)`]},
        {duration: 450, easing: 'cubic-bezier(.4, 0, .2, 1)', pseudoElement: '::view-transition-new(root)'})).catch(() => {});
      t.finished.finally(() => root.classList.remove('theme-vt'));
    } else apply(theme);
    try {
      const r = await fetch(f.action, {method: 'POST', body: new FormData(f)});
      if (!r.ok) throw new Error(r.status);
    } catch (_) {
      apply(prev); f.querySelector(`[value=${prev}]`).checked = true; segSync(f.querySelector('.seg'));
      toast('Could not save the theme.', true);
    }
  }));
  // Settings: change the password without leaving the page; the answer comes as a toast.
  document.querySelectorAll('.pw-form').forEach(f => f.addEventListener('submit', async e => {
    e.preventDefault();
    const btn = f.querySelector('button'); btn.disabled = true;
    try {
      const r = await fetch(f.action, {method: 'POST', body: new FormData(f)});
      const d = await r.json().catch(() => ({ok: false, msg: 'Could not change the password.'}));
      toast(d.msg, !d.ok);
      if (d.ok) { f.reset(); f.closest('details').open = false; }
    } catch (_) { toast('Could not change the password.', true); }
    btn.disabled = false;
  }));
  // Your initials (sidebar): the pop-up with name and email opens just below them.
  const me = document.getElementById('me-pop'), meBtn = document.querySelector('[popovertarget=me-pop]');
  if (me && meBtn) me.addEventListener('beforetoggle', e => {
    if (e.newState !== 'open') return;
    const r = meBtn.getBoundingClientRect();
    me.style.left = r.left + 'px'; me.style.top = (r.bottom + 6) + 'px';
  });
  // Anyone's initials (inventory, history…): click for their name and email, in one shared pop-up.
  const pp = document.getElementById('person-pop');
  if (pp) document.addEventListener('click', e => {
    const c = e.target.closest && e.target.closest('.person-chip');
    if (!c) return;
    e.preventDefault(); e.stopPropagation();
    if (pp.matches(':popover-open') && pp._for === c) { pp.hidePopover(); return; }
    pp.querySelector('.pp-name').textContent = c.dataset.pname || c.textContent.trim();
    pp.querySelector('.pp-email').textContent = c.dataset.pemail;
    const r = c.getBoundingClientRect(), w = 250;
    pp.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
    pp.style.top = (r.bottom + 6 + 120 > innerHeight ? r.top - 6 - 70 : r.bottom + 6) + 'px';
    pp._for = c;
    if (!pp.matches(':popover-open')) pp.showPopover();
  }, true);   // before a table row's own click (which would open the grid instead)
  // Settings: your name, saved when you leave the field.
  document.querySelectorAll('.name-form').forEach(f => {
    f.addEventListener('submit', e => e.preventDefault());
    f.addEventListener('change', async () => {
      try {
        const r = await fetch(f.action, {method: 'POST', body: new FormData(f)});
        if (!r.ok) throw new Error(r.status);
        const d = await r.json();
        document.querySelectorAll('.me-name').forEach(el => el.textContent = d.name || 'No name yet');
        toast(d.name ? 'Name saved.' : 'Name removed.');
      } catch (_) { toast('Could not save your name.', true); }
    });
  });
  // Settings: the slot order of your own boxes. Click the corners in the order of slots 1-4; saved after the fourth.
  // The boxes already on the page are redrawn in place, so a half-filled form stays as it is.
  const XY = {TL: [59, 70], TR: [141, 70], BL: [59, 150], BR: [141, 150]};       // as in branding.CORNERS
  const PXY = {TL: [-14, -18], TR: [3, -18], BL: [-14, 8], BR: [3, 8]};          // as in _puck.html
  const redrawBoxes = (ini, slots, text) => {
    const move = (el, xy) => {
      const from = xy[el.dataset.corner], to = xy[slots[el.dataset.slot - 1]];
      el.setAttribute('transform', `translate(${to[0] - from[0]} ${to[1] - from[1]})`);
    };
    [document, ...[...document.querySelectorAll('template')].map(t => t.content)].forEach(root => {
      root.querySelectorAll('.gridbox[data-falcon]').forEach(b => {
        if (b.dataset.falcon !== ini) return;
        b.querySelectorAll('.gb-slot').forEach(s => move(s, XY));
        const svg = b.querySelector('svg');
        svg.setAttribute('aria-label', svg.getAttribute('aria-label').replace(/(Notch at the top; ).*/, `$1${text}.`));
      });
      root.querySelectorAll('.pk-slot[data-falcon]').forEach(s => { if (s.dataset.falcon === ini) move(s, PXY); });
    });
  };
  document.querySelectorAll('.slots-form').forEach(f => {
    const cells = [...f.querySelectorAll('.sl-slot')], step = f.querySelector('.sl-step'), intro = step.textContent;
    const start = f.querySelector('.sl-start'), reset = f.querySelector('.sl-reset'), label = start.textContent;
    let saved = cells.map(c => c.textContent), picks = null;
    const show = () => {   // back to the saved order
      picks = null; step.textContent = intro; start.textContent = label;
      cells.forEach((c, i) => { c.textContent = saved[i]; c.disabled = true; c.removeAttribute('aria-label'); });
    };
    const ask = () => { step.innerHTML = `Click the corner of <b>slot ${picks.length + 1}</b>.`; };
    const save = async (key, value) => {
      const body = new FormData(); body.append(key, value);
      try {
        const r = await fetch(f.action, {method: 'POST', body});
        if (!r.ok) throw new Error(r.status);
        const d = await r.json();
        saved = cells.map(c => String(d.slots.indexOf(c.dataset.corner) + 1));
        reset.hidden = !d.own;
        redrawBoxes(f.dataset.initials, d.slots, d.text);
        toast(d.own ? 'Your slot order is saved.' : 'Your boxes use the site’s slot order.');
      } catch (_) { toast('Could not save your slot order.', true); }
      show(); start.focus();
    };
    f.addEventListener('submit', e => e.preventDefault());
    start.addEventListener('click', () => {
      if (picks) { show(); return; }
      picks = []; start.textContent = 'Cancel';
      cells.forEach(c => { c.textContent = ''; c.disabled = false; c.setAttribute('aria-label', c.dataset.name); });
      ask(); cells[0].focus();
    });
    cells.forEach(c => c.addEventListener('click', () => {
      if (!picks) return;
      picks.push(c.dataset.corner); c.textContent = picks.length; c.disabled = true; c.removeAttribute('aria-label');
      if (picks.length === 4) save('layout', picks.join(','));
      else { ask(); cells.find(x => !x.disabled).focus(); }
    }));
    reset.addEventListener('click', () => save('reset', '1'));
    document.getElementById('settings-pop')?.addEventListener('toggle', e => { if (e.newState === 'closed' && picks && picks.length < 4) show(); });
  });
  // Settings: reduce motion, for this person on every computer they use.
  document.querySelectorAll('.motion-form').forEach(f => f.addEventListener('change', async e => {
    const on = e.target.checked, root = document.documentElement;
    const apply = v => { if (v) root.dataset.motion = 'reduce'; else delete root.dataset.motion; };
    apply(on);
    try {
      const r = await fetch(f.action, {method: 'POST', body: new FormData(f)});
      if (!r.ok) throw new Error(r.status);
      toast(on ? 'Animations are off.' : 'Animations are on (unless your computer asks for less motion).');
    } catch (_) { apply(!on); e.target.checked = !on; toast('Could not save the setting.', true); }
  }));

  // Show stored UTC timestamps in the viewer's local time.
  // one formatter of each kind, reused: making a new one per date is slow on pages with ~1000 dates
  const fmt = {};
  const fmtOf = (k, o) => fmt[k] || (fmt[k] = new Intl.DateTimeFormat([], o));
  window.localizeTimes = (root = document) => root.querySelectorAll('time[datetime]').forEach(t => {
    // data-plain: a calendar day (e.g. freezing date), shown as-is rather than converted from UTC
    const d = new Date(t.getAttribute('datetime') + ('plain' in t.dataset ? 'T00:00:00' : ''));
    if (isNaN(d)) return;
    t.title = 'plain' in t.dataset ? fmtOf('fd', {dateStyle: 'full'}).format(d)
                                   : fmtOf('ft', {dateStyle: 'full', timeStyle: 'short'}).format(d);
    t.textContent = 'date' in t.dataset ? fmtOf('md', {dateStyle: 'medium'}).format(d)
                                        : fmtOf('mt', {dateStyle: 'medium', timeStyle: 'short'}).format(d);
  });
  localizeTimes();

  const saveScroll = () => { try { sessionStorage.setItem(KEY, String(window.scrollY)); } catch (_) {} };

  // In-page confirmation dialog. (Native confirm() is silently auto-cancelled by some embedded
  // browsers, which made destructive buttons look like they did nothing.)
  const dlg = document.getElementById('confirm-dlg');
  const ask = (msg, okLabel, text) => new Promise(resolve => {
    const input = document.getElementById('confirm-input');
    document.getElementById('confirm-msg').textContent = msg;
    document.getElementById('confirm-ok').textContent = okLabel;
    input.hidden = text === undefined;
    input.value = text ?? '';
    dlg.returnValue = '';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), {once: true});
    dlg.showModal();
    if (input.hidden) document.getElementById('confirm-ok').focus(); else input.select();
  });
  window.askConfirm = (msg, okLabel = 'Confirm') => dlg ? ask(msg, okLabel) : Promise.resolve(true);
  // A question with several answers: choices = [{value, label, cls}]; resolves to the value picked, or null
  // (Cancel, Escape or a click outside). Cancel is always offered, first.
  const cdlg = document.getElementById('choice-dlg');
  window.askChoice = (msg, choices) => new Promise(resolve => {
    if (!cdlg) { resolve(null); return; }
    document.getElementById('choice-msg').textContent = msg;
    const row = cdlg.querySelector('.choice-btns');
    row.replaceChildren(...[{value: '', label: 'Cancel'}, ...choices].map(c => {
      const b = document.createElement('button');
      b.className = 'btn ' + (c.cls || ''); b.value = c.value; b.textContent = c.label;
      return b;
    }));
    cdlg.returnValue = '';
    cdlg.addEventListener('close', () => resolve(cdlg.returnValue || null), {once: true});
    cdlg.showModal();
    row.lastElementChild.focus();
  });
  cdlg?.addEventListener('click', e => { if (e.target === cdlg) cdlg.close(''); });
  // Boxes whose grids were all just discarded: ask, one by one, what to do with each.
  const bq = document.getElementById('box-questions');
  if (bq) (async () => {
    const keys = JSON.parse(bq.textContent);
    const pucks = JSON.parse(document.getElementById('box-pucks').textContent);
    let changed = false;
    for (const k of keys) {
      const [falcon, box] = k.split('/'), name = `${falcon}-${box}`, pk = pucks[k];
      const choices = [{value: 'keep', label: 'Keep it as it is'}];
      if (pk) choices.push({value: 'unpuck', label: `Take it out of puck ${pk.split(' ')[0]}`});
      choices.push({value: 'empty', label: '🗑 Empty the box', cls: 'primary'});
      const action = await askChoice(`Every grid in box ${name} is now discarded${pk ? ` (the box is in puck ${pk})` : ''}. ` +
        `What should happen to the box? Emptying takes the discarded grids out of it, so the box ${pk ? 'and its puck position are' : 'is'} ` +
        'free again; their history keeps where they were.', choices);
      if (!action || action === 'keep') continue;
      const body = new URLSearchParams({falcon, box, action});
      const r = await fetch(bq.dataset.url, {method: 'POST', body});
      const d = await r.json().catch(() => ({ok: false, message: 'That didn\'t work.'}));
      toast(d.message || 'Done.', !d.ok);
      changed = changed || d.ok;
    }
    if (changed) setTimeout(() => location.reload(), 900);
  })();
  // Vitrification method: show only the chosen method's conditions (and its wording).
  // Toggles (.seg): put the sliding thumb under the chosen option. Called again whenever a choice changes,
  // including from scripts (presets, Undo), through showMethod.
  window.segSync = seg => {
    const items = [...seg.children].filter(el => el.matches('label, a'));
    const i = items.findIndex(el => el.matches('a.active') || el.querySelector('input:checked'));
    seg.style.setProperty('--n', items.length);
    seg.style.setProperty('--i', Math.max(i, 0));
    seg.classList.toggle('none', i < 0);
  };
  document.querySelectorAll('.seg').forEach(segSync);
  requestAnimationFrame(() => requestAnimationFrame(() => document.querySelectorAll('.seg').forEach(s => s.classList.add('seg-ready'))));
  // Switching a toggle on the page (SPA / cryo-ET, vitrification method, …): what it shows and hides fades over
  // while its thumb slides. The change is held back in the capture phase and replayed inside a view transition, so
  // every handler's changes land in the new picture; the toggle itself is a live layer of its own (no fading copy).
  const replayed = new WeakSet();
  const fadeSwitches = () => !!document.startViewTransition && !calm();
  document.addEventListener('change', e => {
    const seg = e.isTrusted && !replayed.has(e) && e.target.matches?.('.seg:not([data-no-fade]) input[type=radio]') && e.target.closest('.seg');
    if (!seg || !fadeSwitches() || document.documentElement.classList.contains('vt-busy')) return;
    e.stopImmediatePropagation();
    seg.style.viewTransitionName = 'gk-switch';
    document.documentElement.classList.add('vt-busy');
    const t = document.startViewTransition(() => {
      const again = new Event('change', {bubbles: true});
      replayed.add(again);
      e.target.dispatchEvent(again);
    });
    t.finished.finally(() => { seg.style.viewTransitionName = ''; document.documentElement.classList.remove('vt-busy'); });
  }, true);
  document.addEventListener('change', e => { const s = e.target.closest && e.target.closest('.seg'); if (s) segSync(s); });
  // Where the browser animates page changes (view transitions), the page-tab toggles and the workflow navigator move
  // their thumb as part of the change: a click navigates at once and leaves the old page's thumb where it is. (Started
  // here, the slide would play twice: Firefox keeps drawing the old page until the new one arrives, then slides the
  // thumb again from where it was when clicked.) Elsewhere the thumb slides first, then the page.
  const crossPage = 'onpagereveal' in window && CSS.supports('view-transition-name: x')
    && !calm();
  document.addEventListener('click', e => {   // a link toggle slides over as the next page loads
    const a = e.target.closest && e.target.closest('.seg > a');
    if (crossPage || !a || a.classList.contains('active') || e.metaKey || e.ctrlKey || e.shiftKey) return;
    a.parentNode.querySelectorAll(':scope > a').forEach(x => x.classList.toggle('active', x === a));
    segSync(a.parentNode);
    // let the slide finish before leaving: the next page often arrives within a few milliseconds
    if (!calm()) {
      e.preventDefault();
      setTimeout(() => { location.href = a.href; }, 200);
    }
  });
  // Workflow navigator: base.html puts the highlight under the current link. Where the browser animates page changes
  // (view transitions), it slides the highlight to the new link while the new page comes in, so a click navigates
  // at once. Elsewhere the highlight slides first and the page follows.
  const nav = document.querySelector('.sidebar .nav.has-hl');
  if (nav) {
    const hl = nav.querySelector('.nav-hl');
    const place = a => { if (a) { hl.style.transform = `translateY(${a.offsetTop}px)`; hl.style.height = a.offsetHeight + 'px'; } };
    addEventListener('resize', () => place(nav.querySelector('a.active')));
    requestAnimationFrame(() => requestAnimationFrame(() => nav.classList.add('hl-ready')));
    nav.addEventListener('click', e => {
      const a = e.target.closest('a');
      if (crossPage || !a || a.classList.contains('active') || e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
      nav.querySelectorAll('a').forEach(x => x.classList.toggle('active', x === a));
      if (hl.classList.contains('idle')) {   // coming from a page outside the workflow: appear under the link, don't slide
        nav.classList.remove('hl-ready'); place(a); void hl.offsetHeight;
        nav.classList.add('hl-ready'); hl.classList.remove('idle'); hl.style.opacity = 1;
      } else place(a);
      if (!calm()) {
        e.preventDefault();
        setTimeout(() => { location.href = a.href; }, 220);
      }
    });
  }
  // SPA / cryo-ET (the switch sits in the page header, so it is read through form.elements) and, for cryo-ET,
  // what is on the grid: show only the fields that apply, with their wording.
  window.showMethod = form => {
    const pick = name => { const r = form.elements[name]; return r ? r.value : ''; };
    const mode = pick('em_mode') || 'spa';
    if (mode === 'tomo' && form.elements.vitrification && pick('vitrification') !== 'plunge')
      form.elements.vitrification.value = 'plunge';     // cryo-ET grids are plunge frozen
    const m = pick('vitrification');
    const cells = mode === 'tomo' && pick('tomo_sample') === 'cells';
    if (m) form.querySelectorAll('[data-method]').forEach(el => { el.hidden = el.dataset.method !== m; });
    document.querySelectorAll('[data-em]').forEach(el => { el.hidden = el.dataset.em !== mode; });
    form.querySelectorAll('[data-cells]').forEach(el => { el.hidden = (el.dataset.cells === '1') !== cells; });
    document.querySelectorAll('.seg').forEach(segSync);
  };
  document.addEventListener('change', e => {
    if (['vitrification', 'em_mode', 'tomo_sample'].includes(e.target.name) && e.target.form) showMethod(e.target.form);
  });
  // Flash messages float over the page; all but errors and warnings fade away by themselves.
  document.querySelectorAll('.flash-stack .alert:not(.error):not(.warning)').forEach((a, n) => {
    setTimeout(() => { a.classList.add('fading'); setTimeout(() => a.remove(), 400); }, 6000 + n * 800);
  });
  // In-page replacement for prompt(): the typed text, or null when cancelled.
  window.askText = async (msg, value = '', okLabel = 'OK') =>
    (await ask(msg, okLabel, value)) ? document.getElementById('confirm-input').value : null;
  // Enter in the text field means OK (the dialog's first button, which Enter would pick, is Cancel).
  document.getElementById('confirm-input')?.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); dlg.close('ok'); }
  });
  // Submit a form for real, keeping the clicked button's name/value.
  window.submitForm = (f, submitter) => {
    if (submitter && submitter.name) {
      const i = document.createElement('input');
      i.type = 'hidden'; i.name = submitter.name; i.value = submitter.value; f.append(i);
    }
    if (f.method.toLowerCase() === 'post' && !('nokeep' in f.dataset)) saveScroll();
    f.submit();
  };

  // Keep scroll position across POST -> redirect round trips; honour data-confirm.
  document.addEventListener('submit', async e => {
    const f = e.target;
    if (e.defaultPrevented) return;
    if (f.dataset.confirm) {
      e.preventDefault();
      if (await askConfirm(f.dataset.confirm, f.dataset.confirmOk || 'Confirm')) submitForm(f, e.submitter);
      return;
    }
    if (f.method.toLowerCase() === 'post') {
      // A double click must not send a form twice (e.g. create a whole series twice). Released after a few
      // seconds, so a form whose answer is a download (no page change) can be sent again.
      if (f.dataset.sending) { e.preventDefault(); return; }
      f.dataset.sending = '1';
      setTimeout(() => delete f.dataset.sending, 5000);
      if (!('nokeep' in f.dataset)) saveScroll();
    }
  });
  // A single button that needs a confirmation (its form's other buttons don't): <button data-confirm-btn="…">.
  document.addEventListener('click', async e => {
    const b = e.target.closest('button[data-confirm-btn]');
    if (!b || !b.form) return;
    e.preventDefault();
    if (await askConfirm(b.dataset.confirmBtn || 'Are you sure?', b.dataset.confirmOk || 'Confirm')) submitForm(b.form, b);
  });
  // Back/forward cache: a page shown again must not keep its forms locked.
  window.addEventListener('pageshow', () => document.querySelectorAll('form[data-sending]').forEach(f => delete f.dataset.sending));
  try {
    const y = sessionStorage.getItem(KEY);
    if (y !== null) { sessionStorage.removeItem(KEY); window.scrollTo(0, +y); }
  } catch (_) {}

  // "← Back" links: go back in the browser history (keeps scroll, filters, open inspector) when we
  // came from this site; otherwise follow the link's fallback URL.
  document.addEventListener('click', e => {
    const a = e.target.closest('a[data-back]');
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
    let sameSite = false;
    try { sameSite = document.referrer && new URL(document.referrer).origin === location.origin; } catch (_) {}
    if (sameSite && history.length > 1) { e.preventDefault(); history.back(); }
  });

  // Grid-box carousel (Screening / Acquisition sidebar): browse boxes without reloading the page.
  document.querySelectorAll('.carousel').forEach(car => {
    const scope = car.parentElement;
    const all = [...car.querySelectorAll('.car-item')];
    const jump = scope.querySelector('.car-jump'), pos = scope.querySelector('.car-pos');
    const showRet = scope.querySelector('.car-show-retired');
    const up = car.querySelector('.car-btn.up'), down = car.querySelector('.car-btn.down');
    const STEP = 150, RKEY = 'car-show-retired';
    let items = all, idx = 0, lastWheel = 0;
    try { if (showRet) showRet.checked = localStorage.getItem(RKEY) === '1'; } catch (_) {}

    const keep = it => !('retired' in it.dataset) || 'current' in it.dataset || (showRet && showRet.checked);
    function filter() {
      items = all.filter(keep);
      const kept = new Set(items.map(it => it.dataset.key));
      all.forEach(it => { if (!kept.has(it.dataset.key)) it.hidden = true; });
      [...jump.options].forEach(o => o.hidden = !kept.has(o.value));
    }
    // Only the open box and two on each side are drawn (the outer ones invisible, ready to slide in);
    // the rest stay hidden, their drawings still inert in a <template> until the carousel nears them.
    const NEAR = 2;
    let shown = [];
    function render(animate = true) {
      car.classList.toggle('no-anim', !animate);
      const k = Math.min(1, car.clientHeight / 390);  // the carousel shrinks on short windows; scale the boxes with it
      shown.forEach(it => { if (Math.abs(items.indexOf(it) - idx) > NEAR || !items.includes(it)) it.hidden = true; });
      shown = items.slice(Math.max(0, idx - NEAR), idx + NEAR + 1);
      shown.forEach(it => {
        const d = items.indexOf(it) - idx, a = Math.abs(d);
        const tpl = it.querySelector(':scope > template');
        if (tpl) tpl.replaceWith(tpl.content);
        it.hidden = false;
        it.style.transform = `translate(-50%, -50%) translateY(${d * STEP * k}px) scale(${(d ? 0.56 : 1) * k})`;
        it.style.opacity = d === 0 ? 1 : a === 1 ? 0.5 : 0;
        it.style.zIndex = 10 - a;
        it.classList.toggle('active', d === 0);
        it.inert = a > 1;
        it.querySelectorAll('a').forEach(l => l.tabIndex = d ? -1 : 0);
      });
      if (items[idx]) jump.value = items[idx].dataset.key;
      pos.textContent = items.length > 1 ? `${idx + 1} of ${items.length}` : '';
      up.disabled = idx <= 0; down.disabled = idx >= items.length - 1;
      remember();
    }
    const go = i => {
      const n = Math.max(0, Math.min(items.length - 1, i));
      if (n === idx) return false;
      idx = n; render(); return true;
    };
    // The box being browsed is shared by Screening and Acquisition (per browser tab). A link that
    // names a grid (?grid=…, e.g. clicking a slot or coming from the inventory) opens that grid's box.
    const BKEY = 'car-box';
    function remember() {
      try { if (items[idx]) sessionStorage.setItem(BKEY, items[idx].dataset.key); } catch (_) {}
    }
    let saved = null;
    try { saved = new URLSearchParams(location.search).has('grid') ? null : sessionStorage.getItem(BKEY); } catch (_) {}
    filter();
    const at = key => items.findIndex(it => it.dataset.key === key);
    idx = saved && at(saved) >= 0 ? at(saved) : Math.max(0, items.findIndex(it => 'current' in it.dataset));
    render(false);
    requestAnimationFrame(() => car.classList.remove('no-anim'));

    let resizeT;
    window.addEventListener('resize', () => { clearTimeout(resizeT); resizeT = setTimeout(() => render(false), 100); });
    up.addEventListener('click', () => go(idx - 1));
    down.addEventListener('click', () => go(idx + 1));
    // Clicking a neighbour turns the carousel to it (instead of following a slot link).
    car.querySelector('.car-track').addEventListener('click', e => {
      const it = e.target.closest('.car-item');
      if (it && !it.classList.contains('active')) { e.preventDefault(); go(items.indexOf(it)); }
    });
    // The wheel over the carousel only ever turns it: at the first/last box it stops there instead of
    // scrolling the page (trackpad momentum would otherwise carry on into a page scroll).
    car.addEventListener('wheel', e => {
      const dir = Math.sign(e.deltaY);
      if (!dir) return;
      e.preventDefault();
      if (Date.now() - lastWheel > 180) { lastWheel = Date.now(); go(idx + dir); }
    }, {passive: false});
    car.addEventListener('keydown', e => {
      const to = {ArrowUp: idx - 1, ArrowDown: idx + 1, PageUp: idx - 1, PageDown: idx + 1, Home: 0, End: items.length - 1}[e.key];
      if (to !== undefined) { e.preventDefault(); go(to); }
    });
    let touchY = null;
    car.addEventListener('touchstart', e => { touchY = e.touches[0].clientY; }, {passive: true});
    car.addEventListener('touchend', e => {
      if (touchY === null) return;
      const dy = e.changedTouches[0].clientY - touchY; touchY = null;
      if (Math.abs(dy) > 30) go(idx + (dy < 0 ? 1 : -1));
    });
    jump.addEventListener('change', () => go(items.findIndex(it => it.dataset.key === jump.value)));
    if (showRet) showRet.addEventListener('change', () => {
      const key = items[idx] && items[idx].dataset.key;
      try { localStorage.setItem(RKEY, showRet.checked ? '1' : '0'); } catch (_) {}
      filter();
      idx = Math.max(0, items.findIndex(it => it.dataset.key === key));
      render(false);
      requestAnimationFrame(() => car.classList.remove('no-anim'));
    });
  });

  // Auto-submit selects / file pickers.
  const autoSubmit = el => {
    const f = el.form;
    if (el.dataset.clear) f.querySelectorAll(`[name="${el.dataset.clear}"]`).forEach(x => x.disabled = true);
    if (el.type === 'file') {
      if (!el.files.length) return;
      el.closest('label')?.classList.add('busy');
    }
    if (f.method.toLowerCase() === 'post') saveScroll();
    f.submit();
  };
  // On Windows/Linux the arrow keys change a closed <select> in place, firing "change" on every step. A choice
  // made with the keyboard is sent on Enter, when leaving the field, or after a pause, not on each step.
  let kbdTimer = null;
  const kbdSend = el => { clearTimeout(kbdTimer); el._kbd = false; if (el.value !== el.dataset.was) autoSubmit(el); };
  document.querySelectorAll('select[data-autosubmit]').forEach(el => el.dataset.was = el.value);
  document.addEventListener('keydown', e => {
    const el = e.target;
    if (!el.matches?.('select[data-autosubmit]')) return;
    if (e.key === 'Enter') { e.preventDefault(); kbdSend(el); }
    else if (e.key !== 'Tab' && e.key !== 'Escape') el._kbd = true;
  });
  document.addEventListener('focusout', e => { if (e.target._kbd) kbdSend(e.target); });
  document.addEventListener('change', e => {
    const el = e.target;
    if (!el.matches('[data-autosubmit]')) return;
    if (el._kbd) { clearTimeout(kbdTimer); kbdTimer = setTimeout(() => kbdSend(el), 1500); return; }
    autoSubmit(el);
  });
  document.addEventListener('pointerdown', e => { if (e.target.closest?.('select')) e.target.closest('select')._kbd = false; });

  // Drag & drop onto any upload zone.
  document.querySelectorAll('label[data-drop]').forEach(zone => {
    const input = zone.querySelector('input[type=file]');
    if (!input || input.disabled) return;
    ['dragenter', 'dragover'].forEach(ev => zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.add('drag'); }));
    ['dragleave', 'drop'].forEach(ev => zone.addEventListener(ev, () => zone.classList.remove('drag')));
    zone.addEventListener('drop', e => {
      e.preventDefault();
      const files = [...e.dataTransfer.files];
      if (!files.length) return;
      const dt = new DataTransfer();
      (input.multiple ? files : files.slice(0, 1)).forEach(f => dt.items.add(f));
      input.files = dt.files;
      if (input.matches('[data-autosubmit]')) autoSubmit(input);
      else input.dispatchEvent(new Event('change', {bubbles: true}));
    });
  });
  // Show the chosen filename on non-autosubmit zones (e.g. bulk import).
  document.querySelectorAll('label[data-drop] input[type=file]:not([data-autosubmit])').forEach(inp =>
    inp.addEventListener('change', () => {
      const span = inp.closest('label').querySelector('span');
      if (inp.files.length) span.textContent = '📄 ' + [...inp.files].map(f => f.name).join(', ');
    }));
  // Don't let a stray drop outside a zone navigate away from the page.
  ['dragover', 'drop'].forEach(ev => window.addEventListener(ev, e => {
    // zones whose input is disabled (read-only pages) don't take files either
    const zone = e.target.closest?.('label[data-drop]');
    if (!zone || zone.querySelector('input[type=file]')?.disabled) e.preventDefault();
  }));

  // Autosave forms: POST the whole form on any change, and while typing after a short pause. Saves go out one
  // after another (an older snapshot never lands after a newer one), and anything unsaved is sent when the page
  // is left or hidden, where no "change" event comes.
  document.querySelectorAll('form[data-autosave]').forEach(f => {
    let chain = Promise.resolve(), timer = null, dirty = false;
    const state = f.dataset.state && document.getElementById(f.dataset.state);   // in-card "Saved" note, if any
    const show = (text, cls) => { if (state) { state.textContent = text; state.className = 'save-state ' + cls; } };
    const save = () => {
      clearTimeout(timer);
      if (!dirty) return;
      dirty = false;
      const body = new FormData(f);
      chain = chain.then(async () => {
        try {
          const r = await fetch(f.dataset.autosave, {method: 'POST', body});
          if (r.status === 401) { toast('Your session expired — reload the page and log in again.', true); return; }
          if (!r.ok) throw new Error(await r.text());
          if (state) show('✓ Saved', 'ok'); else toast('Saved ✓');
        } catch (err) { show('Not saved', 'err'); toast('Save failed — ' + (err.message || 'check connection'), true); }
      });
    };
    const flush = () => {
      if (!dirty) return;
      dirty = false; clearTimeout(timer);
      try { fetch(f.dataset.autosave, {method: 'POST', body: new FormData(f), keepalive: true}); } catch (_) {}
    };
    f.addEventListener('input', () => { dirty = true; show('Saving…', 'busy'); clearTimeout(timer); timer = setTimeout(save, 1200); });
    f.addEventListener('change', () => { dirty = true; save(); });
    addEventListener('pagehide', flush);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush(); });
    f.addEventListener('submit', e => e.preventDefault());
  });

  // Lightbox.
  const lb = document.getElementById('lightbox');
  document.addEventListener('click', e => {
    const el = e.target.closest('[data-lightbox]');
    if (!el || !lb) return;
    document.getElementById('lb-title').textContent = el.dataset.title || '🔍 View Image';
    document.getElementById('lb-img').src = el.dataset.lightbox;
    document.getElementById('lb-link').href = el.dataset.orig || el.dataset.lightbox;
    lb.showModal();
  });
  lb?.addEventListener('click', e => { if (e.target === lb) lb.close(); });

  // Grid type builder (Film → Hole → Metal → Mesh). Mirrors gridtypes.compose() in Python.
  document.querySelectorAll('[data-builder]').forEach(root => {
    const cat = JSON.parse(root.dataset.catalog), OTHER = root.dataset.other;
    const sel = n => root.querySelector(`[name=grid_${n}]`);
    const compose = () => {
      const film = sel('film').value;
      if (film === OTHER) return sel('custom').value.trim() || OTHER;
      const [base, extra] = film.split(' + ');
      const label = [base, sel('hole').value, sel('metal').value, sel('mesh').value].filter(Boolean).join(' ');
      return extra ? `${label} + ${extra}` : label;
    };
    const ensure = (s, v) => { if (v && ![...s.options].some(o => o.value === v)) s.add(new Option(v, v)); s.value = v || ''; };
    const refresh = () => {
      const film = sel('film').value, other = film === OTHER;
      root.querySelectorAll('.gb-std').forEach(c => c.hidden = other);
      root.querySelector('.gb-custom').hidden = !other;
      const f = cat.films.find(x => x.name === film), allowed = f && f.metals && f.metals.length ? f.metals : null;
      [...sel('metal').options].forEach(o => { o.disabled = !!allowed && !!o.value && !allowed.includes(o.value); });
      if (allowed && !allowed.includes(sel('metal').value)) sel('metal').value = allowed[0];
      root.querySelector('[data-gb-label]').textContent = compose();
    };
    root.refresh = refresh;
    root.label = compose;
    root.setGrid = g => {
      ensure(sel('film'), g.film || cat.films[0].name);
      ['hole', 'metal', 'mesh'].forEach(k => ensure(sel(k), g[k] || ''));
      sel('custom').value = g.custom || '';
      refresh();
    };
    root.addEventListener('change', refresh);
    root.addEventListener('input', refresh);
    root.querySelectorAll('.chip').forEach(c => c.addEventListener('click', () => {
      root.setGrid(JSON.parse(c.dataset.grid));
      root.classList.remove('changed'); void root.offsetWidth; root.classList.add('changed');
    }));
    refresh();
  });
})();

// Empty boxes panel: tick or untick every box at once.
document.addEventListener('click', e => {
  const btn = e.target.closest('.eb-all'); if (!btn) return;
  const boxes = [...btn.closest('form').querySelectorAll('input[name=box]')];
  const on = !boxes.every(b => b.checked);
  boxes.forEach(b => b.checked = on);
  btn.textContent = on ? 'Untick All' : 'Tick All';
});
document.addEventListener('change', e => {
  const form = e.target.closest?.('.empty-boxes form'); if (!form) return;
  const btn = form.querySelector('.eb-all'), boxes = [...form.querySelectorAll('input[name=box]')];
  if (btn) btn.textContent = boxes.every(b => b.checked) ? 'Untick All' : 'Tick All';
});
