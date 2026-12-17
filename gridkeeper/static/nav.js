// Moving between the workflow's pages without a page load, so the browser tab keeps its title and icon (a page load
// shows a spinner there, and can flicker). The next page is fetched in the background, then its <body> takes the place
// of this one's and its scripts run, as they would after a load. Only the links in LINKS and forms marked data-inplace do
// this; everything else, and anything out of the ordinary (a half-filled form, an error, an expired login), is a normal
// page load.
//
// Runs once, before app.js. app.js and the pages' own scripts run again for every page: whatever they attach to window
// or document, and the timers they start, are recorded here and removed when their page goes. (Listeners on elements
// go with the elements.) So page scripts must stay self-contained: no top-level const/let/function.
(() => {
  const LINKS = '.nav a, a.brand, .page-tabs a, .home-step, .sess-pills a';
  const KEEP = '.sess-pills a';   // these change part of the same page: it stays scrolled where it is
  const root = document.documentElement;
  const parts = u => { const x = new URL(u, location.href); return x.pathname + x.search; };

  // ---- what the current page's scripts leave behind
  const listeners = [], timers = new Set();
  const listen = window.addEventListener.bind(window);
  for (const target of [window, document]) {
    const add = target.addEventListener.bind(target);
    target.addEventListener = (type, fn, opts) => { listeners.push([target, type, fn, opts]); add(type, fn, opts); };
  }
  const _setTimeout = window.setTimeout.bind(window);
  window.setTimeout = (...a) => { const id = _setTimeout(...a); timers.add(id); return id; };
  let saving = 0;   // requests that change something and aren't answered yet
  const _fetch = window.fetch.bind(window);
  const pageFetch = (url, opts) => {
    const r = _fetch(url, opts);
    if ((opts?.method || 'GET').toUpperCase() !== 'GET') { saving++; r.catch(() => {}).finally(() => saving--); }
    return r;
  };
  window.fetch = pageFetch;
  const tearDown = () => {
    listeners.splice(0).forEach(([t, type, fn, opts]) => t.removeEventListener(type, fn, opts));
    timers.forEach(clearTimeout); timers.clear();
    window.fetch = pageFetch;   // app.js wraps it again
  };

  // ---- when a normal page load is the right thing
  const typed = new Set();
  let leaving = false;
  const note = e => {   // typed into a form that isn't saved by itself: a page load lets "Back" bring it back
    const f = e.isTrusted && e.target.form;
    if (f && !f.dataset.autosave && (f.getAttribute('method') || '').toLowerCase() === 'post' && f.closest('.main')) typed.add(f);
  };
  listen('input', note, true); listen('change', note, true);
  const submitting = () => { leaving = true; _setTimeout(() => { leaving = false; }, 5000); };
  listen('submit', e => {   // after app.js, which holds back a second click and asks for confirmations
    if (e.defaultPrevented || e.target.getAttribute('method') === 'dialog') return;   // a dialog closing leaves nothing
    if ('inplace' in e.target.dataset) { e.preventDefault(); send(e.target); } else submitting();
  });
  const _submit = HTMLFormElement.prototype.submit;
  const send = f => (f.getAttribute('method') || '').toLowerCase() === 'post' ? go(f.action, {form: f, keep: true})
    : go(f.action + '?' + new URLSearchParams(new FormData(f)), {keep: true});
  const submit = f => { submitting(); _submit.call(f); };
  HTMLFormElement.prototype.submit = function () { if ('inplace' in this.dataset) send(this); else submit(this); };
  listen('pageshow', e => { if (e.persisted) leaving = false; });

  // ---- the swap
  const assets = doc => [...doc.querySelectorAll('head link[rel=stylesheet], head script[src]')]
    .map(el => el.getAttribute('href') || el.getAttribute('src')).join();
  let appJs = null;
  const appCode = () => appJs ||= _fetch(document.querySelector('head script[src*="app.js"]').src)
    .then(r => { if (!r.ok) throw new Error('app.js'); return r.text(); }).catch(e => { appJs = null; throw e; });
  const run = (code, old) => {
    const s = document.createElement('script');
    s.textContent = code;
    if (old) old.replaceWith(s); else { document.body.append(s); s.remove(); }
  };
  const swap = (doc, code) => {
    tearDown();
    for (const a of ['data-theme', 'data-motion'])
      if (doc.documentElement.hasAttribute(a)) root.setAttribute(a, doc.documentElement.getAttribute(a)); else root.removeAttribute(a);
    root.className = 'vt-in';   // the cross-fade brings the page in; no entry animation of its own on top
    if (document.title !== doc.title) document.title = doc.title;
    document.querySelector('meta[name=csrf-token]').content = doc.querySelector('meta[name=csrf-token]').content;
    document.querySelectorAll('head > style').forEach(s => s.remove());
    document.head.append(...doc.querySelectorAll('head > style'));
    document.body.replaceWith(doc.body);
    typed.clear();
    // scripts of a parsed page don't run by themselves: put in fresh copies, in order, then app.js as after a load
    document.body.querySelectorAll('script:not([type]):not([src])').forEach(s => run(s.textContent, s));
    run(code);
    document.querySelector('.main [autofocus]')?.focus();
  };

  const scrolls = new Map();   // where each page was scrolled to, for Back and Forward
  let shown = parts(location.href), turn = 0;
  const _replace = history.replaceState.bind(history);
  history.replaceState = (...a) => { _replace(...a); shown = parts(location.href); };
  history.scrollRestoration = 'auto';

  // back: Back or Forward was used. keep: stay scrolled where we are. form: send this form (it answers with a redirect to
  // the page to show).
  const go = async (url, {back, keep, form} = {}) => {
    let sent = false;
    const mine = ++turn, hard = () => {
      if (mine !== turn) return;
      if (back) location.reload();
      else if (!form) location.href = url;
      else if (!sent) submit(form);
      else location.href = shown;   // a sent form is never sent again: show what it did
    };
    const halfFilled = () => [...typed].some(f => f !== form && f.isConnected);
    if (halfFilled() || leaving || !document.querySelector('meta[name=csrf-token]')) return hard();
    const slow = _setTimeout(() => root.classList.add('nav-wait'), 250);
    try {
      window.dispatchEvent(new Event('pagehide'));       // autosave forms send what isn't saved yet…
      sessionStorage.removeItem('gk-scroll');            // (only meant for a page reloading itself)
      for (let i = 0; saving && i < 150; i++) await new Promise(r => _setTimeout(r, 20));   // …and it gets there first
      if (saving) return hard();
      const code = await appCode();
      if (mine !== turn) return;
      sent = !!form;
      const res = await _fetch(url, {headers: {Accept: 'text/html'}, ...(form && {method: 'POST', body: new FormData(form)})});
      const html = await res.text();
      if (mine !== turn) return;                         // another link was clicked meanwhile
      if (form && res.redirected) { typed.delete(form); url = res.url; form = null; }   // done; from here on it's an ordinary page
      else if (form) {
        delete form.dataset.sending;
        window.toast?.('That didn’t work. Reload the page and try again.', true);
        return;
      }
      const doc = new DOMParser().parseFromString(html, 'text/html');
      if (!res.ok || !doc.querySelector('.sidebar') || assets(doc) !== assets(document) || halfFilled() || leaving) return hard();
      const change = () => {
        if (mine !== turn) return;
        const y = scrollY;
        if (!back) {
          scrolls.set(shown, scrollY);
          history.scrollRestoration = 'manual';
          const to = res.redirected ? res.url : url;
          history[parts(to) === shown ? 'replaceState' : 'pushState'](null, '', to);
        }
        shown = parts(location.href);
        try { swap(doc, code); } catch (e) { console.error(e); location.reload(); return; }
        scrollTo(0, back ? scrolls.get(shown) || 0 : keep ? y : 0);
      };
      if (!document.startViewTransition || window.gkCalm?.()) return change();
      const t = document.startViewTransition(change);
      t.ready.catch(() => {});
      await t.updateCallbackDone;
      // pages that wait for the end of the animation (the inventory's long list) listen for this
      window.dispatchEvent(Object.assign(new Event('pagereveal'), {viewTransition: t}));
    } catch (e) { hard(); }
    finally { clearTimeout(slow); if (mine === turn) root.classList.remove('nav-wait'); }
  };

  listen('click', e => {
    const a = e.target.closest?.(LINKS);
    if (!a || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || a.target || a.origin !== location.origin) return;
    if (a.hash && parts(a.href) === parts(location.href)) return;   // a place on this page
    e.preventDefault(); e.stopPropagation();
    go(a.href, {keep: a.matches(KEEP)});
  }, true);
  listen('popstate', () => {
    if (parts(location.href) === shown) return;   // only the #part changed
    scrolls.set(shown, scrollY);
    go(location.href, {back: true});
  });
  listen('pagehide', e => { if (e.isTrusted) history.scrollRestoration = 'auto'; });   // a real reload: up to the browser
  listen('load', () => appCode().catch(() => {}));
})();
