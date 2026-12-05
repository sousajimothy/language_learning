/* Reader (issue #44): paste a text, see new / learning / known words,
 * tap a word for its meaning and save it with its sentence.  German, and
 * French since issue #115: the language picked on the home screen (app.js
 * keeps it under 'phone.language') is sent as ?lang= with every call.
 *
 * A thin client over the API (german_pipeline/api.py, german_pipeline/reader.py):
 *   POST /reader/analyse  tokens + sentences, each word marked against the DB
 *   POST /reader/lookup   a tapped word's meaning (stored item, or one LLM call)
 *   POST /reader/save     adds the word with its sentence; duplicates are reported
 * The text stays on this device (localStorage) and is never stored on the server.
 */
(() => {
  'use strict';

  const app = document.getElementById('app');
  const sheet = document.getElementById('sheet');
  const LANG_KEY = 'phone.language';
  const read = (k) => { try { return localStorage.getItem(k) || ''; } catch (e) { return ''; } };
  const LANG = read(LANG_KEY) || 'de';
  const LANG_NAME = read(`${LANG_KEY}.name`);             // "Deutsch", "Français"
  const LANG_EN = { de: 'German', fr: 'French' }[LANG] || 'foreign';
  const SAMPLE_WORD = { de: 'Wort', fr: 'mot' }[LANG] || 'word';      // the marks key
  // One saved text per language; German keeps its old key.
  const TEXT_KEY = LANG === 'de' ? 'reader.text' : `reader.text.${LANG}`;
  const STATUS_LABEL = { new: 'New word', learning: 'Learning', known: 'Known' };
  const STATUS_ICON = { new: '✦', learning: '◐', known: '✓' };

  const S = { text: '', data: null, items: new Map(), selected: null, busy: false };

  // ───────────── Helpers ─────────────
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null) continue;
      if (typeof v === 'boolean') {
        if (k in el) el[k] = v;
        else if (v) el.setAttribute(k, '');
      } else if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v);
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  async function api(path, body) {
    const r = await fetch(`${path}?lang=${encodeURIComponent(LANG)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!r.ok) {
      let msg = `${r.status}`;
      try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : msg; } catch (e) { /* not JSON */ }
      throw new Error(msg);
    }
    return r.json();
  }

  const store = {
    get() { try { return localStorage.getItem(TEXT_KEY) || ''; } catch (e) { return ''; } },
    set(v) { try { localStorage.setItem(TEXT_KEY, v); } catch (e) { /* private mode */ } },
  };

  // ───────────── Paste screen ─────────────
  function pasteScreen() {
    closeSheet();
    const area = h('textarea', {
      class: 'paste', lang: LANG, spellcheck: false, autocapitalize: 'sentences',
      'aria-label': `${LANG_EN} text`, placeholder: `Paste or type a ${LANG_EN} text here…`,
    });
    area.value = S.text || store.get();
    const read = h('button', { class: 'btn primary', type: 'button', onclick: () => readText(area.value) },
      'Read');
    const clear = h('button', { class: 'btn ghost', type: 'button',
      onclick: () => { area.value = ''; store.set(''); area.focus(); } }, 'Clear');
    const kids = [clear];
    if (navigator.clipboard && navigator.clipboard.readText) {
      kids.unshift(h('button', { class: 'btn', type: 'button', onclick: async () => {
        try { area.value = await navigator.clipboard.readText(); } catch (e) { area.focus(); }
      } }, 'Paste'));
    }
    app.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'reader-intro' },
        h('h1', {}, '📖 Reader'),
        h('p', {}, `Paste a ${LANG_EN} text. Words already in your practice are marked; tap any word for its meaning and save the ones you want to learn.`)),
      area,
      h('div', { class: 'paste-actions' }, kids, read),
      h('p', { class: 'privacy' }, 'The text stays on this phone. Only the words you save go into your practice.'),
    ));
    window.scrollTo(0, 0);
  }

  async function readText(text) {
    text = (text || '').trim();
    if (!text) return;
    S.text = text;
    store.set(text);
    app.replaceChildren(h('p', { class: 'loading' }, 'Reading…'));
    try {
      await analyse();
    } catch (e) {
      app.replaceChildren(h('div', { class: 'card' },
        h('p', { class: 'verdict' }, 'Can’t reach the practice server'),
        h('p', { class: 'error' }, e.message),
        h('div', { class: 'stack' },
          h('button', { class: 'btn primary block', type: 'button', onclick: () => readText(text) }, 'Try again'),
          h('button', { class: 'btn block', type: 'button', onclick: pasteScreen }, 'Back to the text'))));
      return;
    }
    renderText();
    window.scrollTo(0, 0);
  }

  async function analyse() {
    const data = await api('/reader/analyse', { text: S.text });
    S.data = data;
    S.items = new Map((data.items || []).map((it) => [it.vocab_id, it]));
  }

  // ───────────── Reading view ─────────────
  function wordButton(tok, i) {
    const status = tok.status || 'new';
    const label = `${tok.text}, ${tok.common ? 'common word' : STATUS_LABEL[status].toLowerCase()}`;
    return h('button', {
      class: `w ${status}`, type: 'button', 'data-i': String(i), 'aria-label': label,
      'data-group': tok.group != null ? String(tok.group) : null,
      onclick: () => openWord(i),
    }, tok.text);
  }

  function renderText() {
    const toks = S.data.tokens;
    const paras = [];
    let p = h('p', { lang: LANG });
    let glue = null;      // an elided word stays on one line with the next one ("l'école", #115)
    toks.forEach((tok, i) => {
      if (tok.kind === 'break') {
        if (/\n[^\S\n]*\n/.test(tok.text) || !p.childNodes.length) {
          if (p.childNodes.length) paras.push(p);
          p = h('p', { lang: LANG });
        } else {
          p.append(h('br'));
        }
      } else if (tok.kind === 'word') {
        const btn = wordButton(tok, i);
        if (glue) {
          glue.append(btn);
          p.append(glue);
          glue = null;
        } else if (/['’]$/.test(tok.text) && toks[i + 1] && toks[i + 1].kind === 'word') {
          glue = h('span', { class: 'nobr' }, btn);
        } else {
          p.append(btn);
        }
      } else {
        p.append(document.createTextNode(tok.text));
      }
    });
    if (p.childNodes.length) paras.push(p);

    const legend = h('ul', { class: 'legend', 'aria-label': 'What the marks mean' },
      h('li', {}, h('span', { class: 'w new', 'aria-hidden': 'true' }, SAMPLE_WORD), 'new'),
      h('li', {}, h('span', { class: 'w learning', 'aria-hidden': 'true' }, SAMPLE_WORD), 'learning'),
      h('li', {}, h('span', { class: 'w known', 'aria-hidden': 'true' }, SAMPLE_WORD), 'known'));

    app.replaceChildren(
      h('div', { class: 'read-top' },
        h('button', { class: 'btn', type: 'button', onclick: pasteScreen }, '← Edit text'),
        h('button', { class: 'btn ghost', type: 'button', onclick: () => { S.text = ''; store.set(''); pasteScreen(); } },
          'New text')),
      legend,
      h('div', { class: 'card text' }, paras),
      h('p', { class: 'privacy' }, 'Tap a word for its meaning. Saved words come up as new words in your daily plan.'),
    );
    if (S.selected != null) markSelected(S.selected);
  }

  function groupIndexes(i) {
    const tok = S.data.tokens[i];
    if (tok.group == null) return [i];
    const out = [];
    S.data.tokens.forEach((t, j) => { if (t.group === tok.group) out.push(j); });
    return out;
  }

  function markSelected(i) {
    app.querySelectorAll('.w.sel').forEach((b) => b.classList.remove('sel'));
    if (i == null) return;
    groupIndexes(i).forEach((j) => {
      const b = app.querySelector(`.w[data-i="${j}"]`);
      if (b) b.classList.add('sel');
    });
  }

  // ───────────── Word sheet ─────────────
  function closeSheet() {
    sheet.hidden = true;
    sheet.replaceChildren();
    document.body.classList.remove('sheet-open');
    S.selected = null;
    markSelected(null);
  }

  function sentenceNode(sentence, words) {
    // The sentence with the tapped word(s) marked.
    const de = h('p', { class: 'de', lang: LANG });
    let rest = sentence;
    for (const w of words) {
      const re = new RegExp(`(^|[^\\p{L}])(${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})(?![\\p{L}])`, 'u');
      const m = re.exec(rest);
      if (!m) continue;
      const at = m.index + m[1].length;
      de.append(rest.slice(0, at), h('mark', {}, m[2]));
      rest = rest.slice(at + m[2].length);
    }
    de.append(rest);
    return de;
  }

  function showSheet(i, parts) {
    sheet.replaceChildren(...parts.filter((p) => p != null));
    sheet.hidden = false;
    document.body.classList.add('sheet-open');
    const tok = S.data.tokens[i];
    const btn = app.querySelector(`.w[data-i="${i}"]`);
    if (btn) {
      const r = btn.getBoundingClientRect();
      const sheetTop = window.innerHeight - sheet.offsetHeight;
      if (r.bottom > sheetTop - 8) window.scrollBy({ top: r.bottom - sheetTop + 40, behavior: 'smooth' });
    }
    return tok;
  }

  function head(i, lemma) {
    const words = groupIndexes(i).map((j) => S.data.tokens[j].text);
    return h('div', { class: 'sheet-head' },
      h('div', {},
        h('p', { class: 'sheet-word', id: 'sheet-word', lang: LANG }, words.join(' … ')),
        lemma && lemma.toLowerCase() !== words.join(' ').toLowerCase()
          ? h('p', { class: 'sheet-lemma', lang: LANG }, lemma) : null),
      h('button', { class: 'icon-btn close-btn', type: 'button', 'aria-label': 'Close', onclick: closeSheet }, '✕'));
  }

  function badge(status, common) {
    return h('span', { class: `badge ${status}` },
      h('span', { 'aria-hidden': 'true' }, STATUS_ICON[status]),
      common ? 'Common word · counted as known' : STATUS_LABEL[status]);
  }

  function context(i, sentenceEn) {
    const tok = S.data.tokens[i];
    const sentence = S.data.sentences[tok.sentence] || '';
    if (!sentence) return null;
    const words = groupIndexes(i).map((j) => S.data.tokens[j].text);
    return h('div', { class: 'ctx' }, sentenceNode(sentence, words),
      sentenceEn ? h('p', { class: 'en' }, sentenceEn) : null);
  }

  function openWord(i) {
    S.selected = i;
    markSelected(i);
    const tok = S.data.tokens[i];
    const item = tok.vocab_id != null ? S.items.get(tok.vocab_id) : null;
    if (item) {
      // In the DB: everything is already here, no request.
      showSheet(i, [
        head(i, item.de),
        badge(item.status),
        h('p', { class: 'meaning' }, item.en || '—'),
        h('p', { class: 'meta' }, item.label),
        context(i),
      ]);
      return;
    }
    lookupWord(i);
  }

  function sentenceOf(i) {
    const tok = S.data.tokens[i];
    return (S.data.sentences[tok.sentence] || '').slice(0, 1000);
  }

  async function lookupWord(i) {
    const tok = S.data.tokens[i];
    showSheet(i, [head(i), badge(tok.status || 'new', tok.common),
      h('p', { class: 'loading' }, 'Looking it up…'), context(i)]);
    let res;
    try {
      res = await api('/reader/lookup', { word: tok.text, sentence: sentenceOf(i) });
    } catch (e) {
      if (S.selected !== i) return;
      showSheet(i, [head(i), badge(tok.status || 'new', tok.common),
        h('p', { class: 'error', role: 'alert' }, `Couldn’t look this word up: ${e.message}`),
        context(i),
        h('div', { class: 'sheet-actions' },
          h('button', { class: 'btn block', type: 'button', onclick: () => lookupWord(i) }, 'Try again'))]);
      return;
    }
    if (S.selected !== i) return;            // the learner tapped another word meanwhile
    const parts = [
      head(i, res.de),
      badge(res.status, res.common),
      h('p', { class: 'meaning' }, res.en || '—'),
      res.form ? h('p', { class: 'meta' }, `Here: ${res.form}`) : null,
      res.in_db ? h('p', { class: 'meta' }, res.label) : null,
      context(i, res.sentence_en),
    ];
    const actions = h('div', { class: 'sheet-actions' });
    if (res.in_db) {
      parts.push(h('p', { class: 'saved-line' }, `Already in your words as “${res.de}”.`));
    } else {
      actions.append(h('button', { class: 'btn primary block', type: 'button', onclick: () => saveWord(i, actions) },
        `Save “${res.de}” to my words`));
    }
    actions.append(h('button', { class: 'btn block', type: 'button', onclick: closeSheet }, 'Close'));
    parts.push(actions);
    showSheet(i, parts);
  }

  async function saveWord(i, actions) {
    if (S.busy) return;
    S.busy = true;
    const tok = S.data.tokens[i];
    actions.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    let res;
    try {
      res = await api('/reader/save', { word: tok.text, sentence: sentenceOf(i) });
    } catch (e) {
      S.busy = false;
      actions.querySelectorAll('button').forEach((b) => { b.disabled = false; });
      actions.prepend(h('p', { class: 'error', role: 'alert' }, `Couldn’t save: ${e.message}`));
      return;
    }
    // Re-mark the whole text so every form of the word updates, keep the place.
    const y = window.scrollY;
    try { await analyse(); renderText(); } catch (e) { /* the save worked; marks update next time */ }
    window.scrollTo(0, y);
    S.busy = false;
    app.querySelectorAll('.w').forEach((b) => {
      const t = S.data.tokens[Number(b.dataset.i)];
      if (t && t.vocab_id === res.vocab_id) b.classList.add('saved-now');
    });
    if (S.selected !== i) return;
    actions.replaceChildren(
      h('p', { class: 'saved-line', role: 'status' },
        res.duplicate ? `Already in your words as “${res.de}”.`
          : `Saved “${res.de}”. It comes up as a new word in your daily plan, with this sentence as its example.`),
      h('button', { class: 'btn block', type: 'button', onclick: closeSheet }, 'Close'));
    const b = sheet.querySelector('.badge');
    if (b) b.replaceWith(badge(res.status));
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !sheet.hidden) closeSheet();
  });

  // ───────────── Theme (same as the app) ─────────────
  const THEME_BG = { light: '#f7f3ec', dark: '#15130f' };
  const darkMQ = window.matchMedia('(prefers-color-scheme: dark)');
  const effectiveTheme = () =>
    document.documentElement.getAttribute('data-theme') || (darkMQ.matches ? 'dark' : 'light');

  function paintThemeColor() {
    if (!document.documentElement.getAttribute('data-theme')) return;
    document.querySelectorAll('meta[name="theme-color"]').forEach((m) => {
      m.setAttribute('content', THEME_BG[effectiveTheme()]);
    });
  }

  document.getElementById('theme-toggle').addEventListener('click', () => {
    const next = effectiveTheme() === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('phone.theme', next); } catch (e) { /* private mode */ }
    paintThemeColor();
  });
  paintThemeColor();

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('../sw.js', { scope: '../' }).catch(() => { /* http: no SW */ });
    });
  }

  // The top bar names the language (#115), as on the home screen.
  const brand = document.querySelector('.brand span');
  if (brand && LANG_NAME) brand.textContent = LANG_NAME;

  // Straight to the text when one was read before.
  S.text = store.get();
  if (S.text) readText(S.text); else pasteScreen();
})();
