/* AI tutor (issue #45): a short chat in German or French (#119) that brings
 * in the learner's due and weak words, with a more natural way to say things
 * as it goes.  The language is the one picked on the home screen; every call
 * sends it as ?lang=.
 *
 * A thin client over the API (german_pipeline/api.py, german_pipeline/tutor.py):
 *   POST /tutor/start   the words in play and the tutor's first message
 *   POST /tutor/turn    the tutor's reply, corrections, the words used (one LLM call)
 *   POST /tutor/finish  words used and the corrections without duplicates (no LLM)
 *   POST /tutor/save    the ticked corrections become contrast cards
 * "Practise them now" opens the app at #cards=<ids> (GET /tutor/cards).
 * The conversation stays on this phone (localStorage, one chat per language)
 * and is sent with each turn; the server keeps no chat text.
 */
(() => {
  'use strict';

  const app = document.getElementById('app');
  const LANG_KEY = 'phone.language';
  const read = (k) => { try { return localStorage.getItem(k) || ''; } catch (e) { return ''; } };
  const LANG = read(LANG_KEY) || 'de';
  const LANG_NAME = read(`${LANG_KEY}.name`);             // "Deutsch", "Français"
  // One chat per language; German keeps its old key.
  const KEY = LANG === 'de' ? 'tutor.state' : `tutor.state.${LANG}`;
  // Wording per language; the topics match the profiles' tutor_topics.
  const WORDS = {
    de: { name: 'German', keys: ['ä', 'ö', 'ü', 'ß'], placeholder: 'Schreib auf Deutsch…',
      ownTopic: 'Or your own topic, e.g. „mein Garten“', well: 'Schön gemacht! 🎉',
      topics: ['Alltag', 'Arbeit', 'Wochenende', 'Essen & Trinken', 'Reisen', 'Familie & Freunde'] },
    fr: { name: 'French', keys: ['é', 'è', 'ê', 'à', 'â', 'ç', 'ô', 'û', 'ù', 'ë', 'ï', 'î', 'œ'],
      placeholder: 'Écris en français…', ownTopic: 'Or your own topic, e.g. « mon jardin »',
      well: 'Bien joué ! 🎉',
      topics: ['La vie quotidienne', 'Le travail', 'Le week-end', 'Manger et boire', 'Les voyages',
        'La famille et les amis'] },
  };
  const W = WORDS[LANG] || WORDS.de;
  const TOPICS = W.topics;
  const REASON = { due: 'due today', weak: 'tricky lately', learning: 'still learning' };

  // { topic, targets, maxTurns, messages: [{role, text, en, corrections, used}], used: [ids], done }
  let S = null;
  let busy = false;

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
    for (const kid of kids.flat(Infinity)) {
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
      let msg = `Server error ${r.status}`;
      try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : msg; } catch (e) { /* not JSON */ }
      throw new Error(msg);
    }
    return r.json();
  }

  const store = {
    load() { try { return JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (e) { return null; } },
    save() { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) { /* private mode */ } },
    clear() { try { localStorage.removeItem(KEY); } catch (e) { /* private mode */ } },
  };

  const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  const learnerTurns = () => S.messages.filter((m) => m.role === 'learner').length;
  const history = () => S.messages.filter((m) => !m.pending).map((m) => ({ role: m.role, text: m.text }));
  const allCorrections = () => S.messages.flatMap((m) => m.corrections || []);

  // ───────────── Start ─────────────
  function startScreen(error) {
    const chips = [['', 'Tutor’s choice'], ...TOPICS.map((t) => [t, t])].map(([value, label], i) =>
      h('label', { class: 'topic' },
        h('input', { type: 'radio', name: 'topic', value, checked: i === 0 }), label));
    const own = h('input', { class: 'own-topic', type: 'text', lang: LANG, maxlength: '80',
      placeholder: W.ownTopic, 'aria-label': 'Your own topic',
      oninput: () => { if (own.value.trim()) app.querySelectorAll('input[name=topic]').forEach((r) => { r.checked = false; }); } });
    const go = h('button', { class: 'btn primary block', type: 'button', onclick: () => {
      const picked = app.querySelector('input[name=topic]:checked');
      begin(own.value.trim() || (picked ? picked.value : ''));
    } }, 'Start chatting');
    app.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'tutor-intro' },
        h('h1', {}, '💬 Tutor'),
        h('p', {}, `A short chat in ${W.name}. The tutor brings in a few words you’re due to review or still learning, and shows a more natural way to say things as you go. At the end you can keep the ones you want as practice cards.`)),
      h('fieldset', { class: 'topics' }, h('legend', { class: 'label' }, 'Topic'), chips),
      own,
      h('div', { class: 'stack', style: 'margin-top:14px' }, go),
      error ? h('p', { class: 'error', role: 'alert' }, error) : null,
      h('p', { class: 'fine' }, `Up to 8 messages · each reply takes about 10 seconds · the chat stays on this phone.`),
    ));
    window.scrollTo(0, 0);
  }

  async function begin(topic) {
    if (busy) return;
    busy = true;
    app.replaceChildren(h('div', { class: 'card center', role: 'status' },
      h('p', { class: 'loading', style: 'margin:8px 0' }, 'Picking your words and warming up the tutor…'),
      h('p', { class: 'fine' }, 'This takes about 10 seconds.')));
    try {
      const r = await api('/tutor/start', { topic });
      S = { topic: r.topic, targets: r.targets, maxTurns: r.max_turns, used: [], done: false,
        messages: [{ role: 'tutor', text: r.reply, en: r.reply_en }] };
      store.save();
      busy = false;
      chat();
    } catch (e) {
      busy = false;
      startScreen(e.message);
    }
  }

  // ───────────── Chat ─────────────
  function wordsPanel() {
    const used = new Set(S.used);
    const n = S.targets.filter((t) => used.has(t.vocab_id)).length;
    return h('section', { class: 'card words', 'aria-label': 'Words in play' },
      h('div', { class: 'words-head' }, h('b', {}, 'Words to use'), h('span', {}, `${n} of ${S.targets.length} used`)),
      h('ul', { class: 'word-chips' }, S.targets.map((t) => {
        const on = used.has(t.vocab_id);
        return h('li', { class: `word-chip${on ? ' used' : ''}`, title: `${t.en} · ${REASON[t.reason] || ''}` },
          on ? h('span', { class: 'tick', 'aria-label': 'used' }, '✓') : null,
          h('span', { lang: LANG }, t.de), h('small', {}, t.en));
      })));
  }

  function naturalBox(corrections) {
    if (!corrections || !corrections.length) return null;
    return h('div', { class: 'natural' },
      h('p', { class: 'head' }, corrections.length === 1 ? 'A more natural way to say it' : 'More natural ways to say it'),
      corrections.map((c) => h('p', {},
        h('span', { class: 'pair', lang: LANG }, h('span', { class: 'was' }, c.wrong),
          h('span', { class: 'arrow', 'aria-label': 'becomes' }, '→'), h('span', { class: 'now' }, c.right)),
        c.note ? [' ', h('span', { class: 'why' }, c.note)] : null)));
  }

  function bubble(m) {
    if (m.role === 'learner') {
      return h('div', { class: 'msg learner' },
        h('div', { class: 'bubble', lang: LANG }, m.text), naturalBox(m.corrections));
    }
    const en = m.en ? h('p', { class: 'en-text', hidden: true }, m.en) : null;
    const toggle = m.en ? h('button', { class: 'en-toggle', type: 'button', 'aria-expanded': 'false',
      onclick: (e) => {
        en.hidden = !en.hidden;
        e.target.setAttribute('aria-expanded', String(!en.hidden));
        e.target.textContent = en.hidden ? 'Show English' : 'Hide English';
      } }, 'Show English') : null;
    return h('div', { class: 'msg tutor' }, h('div', { class: 'bubble', lang: LANG }, m.text), toggle, en);
  }

  function typing() {
    return h('div', { class: 'msg tutor typing', role: 'status' },
      h('div', { class: 'bubble' }, 'Tutor is writing ', h('span', { class: 'dots', 'aria-hidden': 'true' },
        h('span', {}, '•'), h('span', {}, '•'), h('span', {}, '•'))),
      h('p', { class: 'en-text' }, 'About 10 seconds…'));
  }

  function insertAtCaret(input, ch) {
    const a = input.selectionStart ?? input.value.length;
    const b = input.selectionEnd ?? input.value.length;
    input.value = input.value.slice(0, a) + ch + input.value.slice(b);
    input.setSelectionRange(a + ch.length, a + ch.length);
    input.focus();
  }

  function composer(draft, error) {
    const left = S.maxTurns - learnerTurns();
    const finishBtn = learnerTurns()
      ? h('button', { class: 'btn ghost', type: 'button', onclick: finish }, 'Finish & review') : null;
    if (S.done || left <= 0) {
      return h('div', { class: 'composer' }, h('div', { class: 'composer-box' },
        h('p', { class: 'left' }, 'That’s the end of this chat.'),
        h('button', { class: 'btn primary block', type: 'button', onclick: finish }, 'Review the chat')));
    }
    const area = h('textarea', { lang: LANG, rows: '2', maxlength: '500', autocapitalize: 'sentences',
      spellcheck: 'false', enterkeyhint: 'send', 'aria-label': `Your message in ${W.name}`,
      placeholder: W.placeholder });
    area.value = draft || '';
    const grow = () => { area.style.height = 'auto'; area.style.height = `${Math.min(area.scrollHeight + 2, window.innerHeight * 0.3)}px`; };
    area.addEventListener('input', grow);
    area.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && window.matchMedia('(pointer: fine)').matches) {
        e.preventDefault();
        send(area.value);
      }
    });
    const keys = W.keys.map((ch) => h('button', { class: 'key', type: 'button', tabindex: '-1',
      'aria-label': `Insert ${ch}`, onmousedown: (e) => e.preventDefault(), onclick: () => insertAtCaret(area, ch) }, ch));
    setTimeout(grow, 0);
    return h('div', { class: 'composer' }, h('form', { class: 'composer-box',
      onsubmit: (e) => { e.preventDefault(); send(area.value); } },
      error ? h('p', { class: 'error', role: 'alert' }, error) : null,
      area,
      // Many accent keys (French) scroll in one row, so the message box stays in view.
      h('div', { class: 'composer-row' }, h('div', { class: keys.length > 6 ? 'keys many' : 'keys' }, keys),
        h('button', { class: 'btn primary', type: 'submit', disabled: busy }, busy ? '…' : 'Send')),
      h('p', { class: 'left' }, h('span', {}, `${plural(left, 'message')} left`), finishBtn)));
  }

  function chat(draft, error) {
    const list = h('div', { class: 'chat', 'aria-live': 'polite' }, S.messages.map(bubble), busy ? typing() : null);
    app.replaceChildren(
      h('div', { class: 'read-top' },
        h('button', { class: 'btn', type: 'button', onclick: newChat }, '← New chat'),
        S.topic ? h('span', { class: 'chip' }, S.topic) : null),
      wordsPanel(), list, composer(draft, error));
    // The composer follows the chat, so the page end shows the newest message just above it.
    requestAnimationFrame(() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'smooth' }));
    if (!busy) {
      const ta = app.querySelector('.composer textarea');
      if (ta && error) ta.focus({ preventScroll: true });
    }
  }

  async function send(text) {
    text = (text || '').trim();
    if (!text || busy || S.done) return;
    busy = true;
    const hist = history();
    S.messages.push({ role: 'learner', text, pending: true });
    chat();
    try {
      const r = await api('/tutor/turn', { targets: S.targets.map((t) => t.vocab_id), topic: S.topic,
        history: hist, message: text });
      const mine = S.messages[S.messages.length - 1];
      delete mine.pending;
      mine.corrections = r.corrections;
      mine.used = r.used;
      S.used = [...new Set([...S.used, ...r.used])];
      S.messages.push({ role: 'tutor', text: r.reply, en: r.reply_en });
      S.done = r.done;
      store.save();
      busy = false;
      chat();
    } catch (e) {
      S.messages.pop();                       // not sent: back into the box
      busy = false;
      chat(text, `${e.message} Your message is still here; tap Send to try again.`);
    }
  }

  function newChat() {
    if (busy) return;
    if (S && learnerTurns() && !window.confirm('Start a new chat? This one will be cleared (nothing is saved).')) return;
    S = null;
    store.clear();
    startScreen();
  }

  // ───────────── End of the chat ─────────────
  async function finish() {
    if (busy) return;
    busy = true;
    app.replaceChildren(h('p', { class: 'loading' }, 'Looking back over the chat…'));
    let sum;
    try {
      sum = await api('/tutor/finish', { targets: S.targets.map((t) => t.vocab_id), history: history(),
        corrections: allCorrections() });
    } catch (e) {
      busy = false;
      app.replaceChildren(h('div', { class: 'card' },
        h('p', { class: 'error' }, e.message),
        h('div', { class: 'stack' },
          h('button', { class: 'btn primary block', type: 'button', onclick: finish }, 'Try again'),
          h('button', { class: 'btn block', type: 'button', onclick: () => chat() }, 'Back to the chat'))));
      return;
    }
    busy = false;
    S.done = true;
    store.save();
    summary(sum);
  }

  function summary(sum) {
    const used = new Set(sum.used);
    const usedWords = S.targets.filter((t) => used.has(t.vocab_id));
    const rest = S.targets.filter((t) => !used.has(t.vocab_id));
    const parts = [h('h1', {}, W.well),
      h('p', {}, `${plural(sum.learner_turns, 'message')} in ${W.name}.`)];
    if (usedWords.length) {
      parts.push(h('p', {}, 'You used ', usedWords.map((t, i) => [i ? ', ' : '', h('b', { lang: LANG }, t.de)]), '.'));
    }
    if (rest.length) {
      parts.push(h('p', { class: 'muted' }, 'Next time maybe: ', rest.map((t, i) => [i ? ', ' : '', h('span', { lang: LANG }, t.de)]), '.'));
    }

    const fresh = sum.corrections.filter((c) => c.saved_id == null);
    const already = sum.corrections.filter((c) => c.saved_id != null);
    parts.push(h('h2', {}, 'More natural ways to say it'));
    if (!sum.corrections.length) {
      parts.push(h('p', {}, 'Everything you wrote read naturally — nothing to save this time.'));
    } else {
      parts.push(h('p', { class: 'muted' }, 'Tick the ones you want to practise. They become cards: the sentence with a gap, and you type the natural form.'));
      const boxes = [];
      const items = sum.corrections.map((c) => {
        const saved = c.saved_id != null;
        const box = saved ? null : h('input', { type: 'checkbox', checked: true, 'aria-label': `Save ${c.right}` });
        if (box) boxes.push([box, c]);
        return h('li', {}, h(saved ? 'div' : 'label', { class: `corr${saved ? ' saved' : ''}` },
          box || h('span', { 'aria-hidden': 'true' }, '✓'),
          h('span', { class: 'pair', lang: LANG }, h('span', { class: 'was' }, c.wrong),
            h('span', { class: 'arrow', 'aria-label': 'becomes' }, '→'), h('span', { class: 'now' }, c.right)),
          c.note ? h('p', { class: 'ctx' }, c.note) : null,
          c.sentence ? h('p', { class: 'ctx', lang: LANG }, h('i', {}, c.sentence)) : null,
          saved ? h('p', { class: 'ctx' }, h('span', { class: 'saved-tag' }, 'Already in your practice')) : null));
      });
      parts.push(h('ul', { class: 'corr-list' }, items));
      if (fresh.length) {
        const save = h('button', { class: 'btn primary block', type: 'button' }, `Save ${plural(fresh.length, 'card')}`);
        const refresh = () => {
          const n = boxes.filter(([b]) => b.checked).length;
          save.textContent = n ? `Save ${plural(n, 'card')}` : 'Nothing ticked';
          save.disabled = !n;
        };
        boxes.forEach(([b]) => b.addEventListener('change', refresh));
        save.addEventListener('click', () => saveCards(boxes.filter(([b]) => b.checked).map(([, c]) => c), already, save));
        parts.push(h('div', { class: 'stack', id: 'save-slot' }, save));
      } else if (already.length) {
        parts.push(practiseNow(already.map((c) => c.saved_id), 'These are already in your practice.'));
      }
    }
    parts.push(h('div', { class: 'stack', style: 'margin-top:14px' },
      h('button', { class: 'btn block', type: 'button', onclick: () => { S = null; store.clear(); startScreen(); } }, 'New chat'),
      h('a', { class: 'btn block ghost', href: '../' }, 'Back to today')));
    app.replaceChildren(h('div', { class: 'card sum' }, parts));
    window.scrollTo(0, 0);
  }

  function practiseNow(ids, text) {
    return h('div', { class: 'stack' },
      h('p', { class: 'done-line', role: 'status' }, text),
      h('a', { class: 'btn primary block', href: `../#cards=${ids.join(',')}` }, 'Practise them now'));
  }

  async function saveCards(list, already, btn) {
    if (busy || !list.length) return;
    busy = true;
    btn.disabled = true;
    btn.textContent = 'Saving…';
    const slot = document.getElementById('save-slot');
    try {
      const r = await api('/tutor/save', { corrections: list.map(({ saved_id, ...c }) => c) });
      busy = false;
      const ids = [...r.results.map((x) => x.vocab_id), ...already.map((c) => c.saved_id)];
      const text = `Saved ${plural(r.added, 'card')}${r.duplicates ? ` (${r.duplicates} already there)` : ''}. They come back as “More natural” cards in your daily plan.`;
      app.querySelectorAll('.corr input').forEach((b) => { b.disabled = true; });
      slot.replaceWith(practiseNow([...new Set(ids)], text));
      S.saved = true;
      store.save();
    } catch (e) {
      busy = false;
      btn.disabled = false;
      btn.textContent = 'Try saving again';
      if (!slot.querySelector('.error')) slot.prepend(h('p', { class: 'error', role: 'alert' }, e.message));
    }
  }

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

  const brand = document.querySelector('.brand span');
  if (brand && LANG_NAME) brand.textContent = LANG_NAME;

  // Back to an unfinished chat; a finished one goes straight to its review.
  S = store.load();
  if (S && Array.isArray(S.messages) && S.messages.length && Array.isArray(S.targets)) {
    S.messages = S.messages.filter((m) => !m.pending);
    if (S.done && learnerTurns()) finish(); else chat();
  } else {
    S = null;
    startScreen();
  }
})();
