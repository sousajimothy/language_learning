/* Phone app: today's session (issue #33).
 *
 * A thin client over the practice API (german_pipeline/api.py):
 *   GET  /queue    today's plan and drills (scheduling lives in the engine)
 *   POST /answers  grades the answer, saves the attempt and the schedule
 *   GET  /explainers, /explainers/{slug}/exercises, POST /explainers/{slug}/answers
 *                  grammar explainers and their exercises (issue #42); the
 *                  explainer pages are /app/explainers/{slug}, whose Practise
 *                  button opens this app at #practice={slug}
 *   GET  /grammar?lang=  the Grammar hub (issue #104): one Grammar card on
 *                  the home screen opens #grammar, the topics by level and group
 *   GET  /tutor/cards?lang=  contrast cards saved from a tutor chat (issue #45); the
 *                  tutor's "Practise them now" opens this app at #cards={ids}
 *   GET  /languages  the language profiles (issue #101): greetings, accent keys
 *                  and wording come from there, not from this file
 *   GET  /audio/{id}?kind=word|sentence  the item or its example read aloud
 *                  (issues #105, #132); a 🔊 button in the feedback
 * The language switch on the home screen (issue #103) picks the language
 * practised; it is kept on the device and sent as `lang` with each call
 * (queue, answers, sessions, grammar).  Without it the API uses German.
 * Nothing is graded or scheduled here.
 */
(() => {
  'use strict';

  const app = document.getElementById('app');
  const EXTRA_N = 10;
  const DRILL_LABEL = {
    en_to_de: 'Translate', article: 'Article', cloze: 'Fill the gap', sep_verb: 'Verb',
    grammar_form: 'Grammar', grammar_choice: 'Grammar', mcq_en_to_de: 'Choose', mcq_article: 'Article',
    contrast: 'More natural',
  };
  // How to answer: the API sends it as `help` (sep_verbs.INSTRUCTION, explainer instructions).
  const PLACEHOLDER = { sep_verb: 'Type the verb…', grammar_form: 'Type the missing words…',
    contrast: 'Type the natural form…' };
  const EN_PROMPT = new Set(['en_to_de', 'mcq_en_to_de', 'grammar_choice']);
  // The language being practised (issue #103): chosen on the home screen,
  // kept on this device.  German until one is chosen.
  const DEFAULT_LANGUAGE = 'de';
  const LANG_KEY = 'phone.language';
  let LANGS = [];       // every profile from GET /languages
  let LANG = null;      // the active one

  const S = { items: [], i: 0, results: [], extra: false, busy: false, shownAt: 0, goal: null,
    explainer: null };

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

  function show(...nodes) {
    app.replaceChildren(...nodes);
    window.scrollTo(0, 0);
  }

  async function api(path, body) {
    const opts = body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    const r = await fetch(path, opts);
    if (!r.ok) throw new Error(`${r.status} ${(await r.text()).slice(0, 200)}`);
    return r.json();
  }

  const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + 's')}`;

  function savedLanguage() {
    try { return localStorage.getItem(LANG_KEY) || DEFAULT_LANGUAGE; } catch (e) { return DEFAULT_LANGUAGE; }
  }

  // The active language's profile (greetings, accent keys, wording), fetched once.
  async function loadLanguage() {
    if (!LANG) {
      LANGS = await api('/languages');
      LANG = LANGS.find((l) => l.code === savedLanguage()) || LANGS[0];
      paintBrand();
    }
    return LANG;
  }
  const langCode = () => (LANG ? LANG.code : savedLanguage());
  const ui = (key, fallback) => (LANG && LANG.ui[key]) || fallback;
  // `path` with the active language added (issue #103).
  const withLang = (path) => `${path}${path.includes('?') ? '&' : '?'}lang=${encodeURIComponent(langCode())}`;

  // The top bar shows the active language's own name ("Deutsch", "Français");
  // the installed app is called Lingua (manifest.json).
  function paintBrand() {
    const name = document.querySelector('.brand span');
    if (name && LANG) name.textContent = LANG.native_name;
    try { localStorage.setItem(`${LANG_KEY}.name`, LANG.native_name); } catch (e) { /* private mode */ }
  }

  function setLanguage(code) {
    const next = LANGS.find((l) => l.code === code);
    if (!next || next === LANG) return;
    LANG = next;
    try { localStorage.setItem(LANG_KEY, code); } catch (e) { /* private mode: this visit only */ }
    paintBrand();
    home();
  }

  // One button per language; the pressed one is being practised.
  function languageSwitch() {
    if (LANGS.length < 2) return null;
    return h('div', { class: 'lang-switch', role: 'group', 'aria-label': 'Language' },
      LANGS.map((l) => h('button', {
        type: 'button', class: 'lang-opt', 'aria-pressed': String(l.code === langCode()),
        lang: l.code, onclick: () => setLanguage(l.code),
      }, h('b', {}, l.label), ' ', l.native_name)));
  }

  function greeting() {
    if (!LANG) return 'Hello';
    const hr = new Date().getHours();
    return LANG.greetings[hr < 11 ? 0 : hr < 18 ? 1 : 2];
  }

  function longDate(iso) {
    const d = new Date(iso + 'T12:00:00');
    return d.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' });
  }

  // "Am Wochenende ____ ich …\n  (to get up, 2 words)" → gap spans + hint line.
  function promptParts(prompt) {
    const [main, ...rest] = String(prompt).split('\n');
    const hint = rest.join(' ').trim().replace(/^\((.*)\)$/, '$1');
    const pieces = main.split('____');
    const nodes = [];
    pieces.forEach((p, i) => {
      if (i) nodes.push(h('span', { class: 'gap', 'aria-label': 'gap' }));
      nodes.push(p);
    });
    return { nodes, hint };
  }

  function ring(done, total) {
    const r = 40, c = 2 * Math.PI * r;
    const frac = total ? Math.min(1, done / total) : 0;
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 100 100');
    svg.setAttribute('class', 'ring');
    svg.setAttribute('aria-hidden', 'true');
    svg.innerHTML =
      `<circle class="track" cx="50" cy="50" r="${r}"/>` +
      `<circle class="fill" cx="50" cy="50" r="${r}" stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - frac)}"/>` +
      `<text x="50" y="50">${Math.round(frac * 100)}%</text>`;
    return svg;
  }

  // Daily streak (issue #11): the engine's own friendly line, never about a lost streak.
  function streakLine(st) {
    if (!st) return null;
    const lit = st.current > 0;
    return h('p', { class: `streak${lit ? ' lit' : ''}${st.practiced_today ? ' today' : ''}` },
      h('span', { class: 'flame', 'aria-hidden': 'true' }, lit ? '🔥' : '🌱'),
      lit ? h('b', { class: 'streak-n', 'aria-label': `${plural(st.current, 'day')} streak` },
        String(st.current)) : null,
      h('span', { class: 'streak-msg' }, st.message));
  }

  // One id per session (issue #17); crypto.randomUUID needs https, so build one.
  const newSessionId = () =>
    `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;

  const fmtXp = (n) => Number(n).toLocaleString('en-US').replace(/,/g, ' ');

  // Level and XP (issue #12): total XP, a bar through the current level.
  function levelRow(x) {
    if (!x) return null;
    const span = x.next_level_at - x.level_start;
    const frac = span ? Math.min(1, (x.total - x.level_start) / span) : 0;
    return h('div', { class: 'level' },
      h('div', { class: 'level-top' },
        h('b', {}, `Level ${x.level}`),
        h('span', { class: 'level-xp' }, `${fmtXp(x.total)} XP`)),
      h('div', { class: 'level-bar', role: 'progressbar', 'aria-label': `Level ${x.level} progress`,
        'aria-valuemin': String(x.level_start), 'aria-valuemax': String(x.next_level_at),
        'aria-valuenow': String(x.total) },
        h('span', { style: `width:${(frac * 100).toFixed(1)}%` })),
      h('p', { class: 'level-next' },
        `${fmtXp(x.to_next)} XP to Level ${x.level + 1}`,
        x.today ? ` · +${fmtXp(x.today)} today` : ''));
  }

  // Daily goal and streak freezes (issue #35).
  function freezeText(st) {
    if (!st) return null;
    if (st.freezes) return `🧊 ${plural(st.freezes, 'streak freeze')}`;
    if (st.next_freeze_in) return `🧊 a streak freeze after ${plural(st.next_freeze_in, 'more goal day')}`;
    return null;
  }

  function goalLine(g, st) {
    if (!g) return null;
    const freeze = freezeText(st);
    return h('p', { class: `goal-line${g.met ? ' met' : ''}` },
      h('span', { class: 'goal-main' },
        g.met ? '🎯 Daily goal met ' : '🎯 Daily goal ',
        h('b', {}, `${g.done} / ${g.goal}`)),
      freeze ? h('span', { class: 'goal-freeze' }, freeze) : null);
  }

  // ───────────── Screens ─────────────
  function showError(message, retry) {
    show(h('div', { class: 'card' },
      h('p', { class: 'verdict' }, 'Can’t reach the practice server'),
      h('p', { class: 'muted' }, 'Is the PC on and the API running? Your answers so far are saved.'),
      h('p', { class: 'error' }, message),
      h('button', { class: 'btn primary block', type: 'button', onclick: retry }, 'Try again'),
    ));
  }

  async function home() {
    show(h('p', { class: 'loading' }, 'Loading today’s plan…'));
    let q;
    try {
      await loadLanguage();
      q = await api(withLang('/queue'));
    } catch (e) {
      return showError(e.message, home);
    }
    const p = q.plan;
    const parts = [];
    parts.push(languageSwitch());
    parts.push(h('h1', { class: 'hello' }, greeting()));
    parts.push(h('p', { class: 'date' }, longDate(q.date)));
    parts.push(streakLine(q.streak));
    parts.push(goalLine(q.goal, q.streak));
    parts.push(levelRow(q.xp));

    parts.push(h('div', { class: 'ring-row' },
      ring(p.done_today, p.planned_today),
      h('div', { class: 'ring-label' },
        h('b', {}, String(p.done_today)), ` of ${plural(p.planned_today, 'item')} done today`),
    ));

    if (p.welcome_back && !p.done_today) {
      parts.push(h('p', { class: 'note' },
        h('b', {}, 'Welcome back! '),
        'Today starts with a few words you know well, and no new words. The rest is spread over the next days.'));
    }

    if (p.done_for_today) {
      parts.push(h('p', { class: 'note done' },
        h('b', {}, 'Done for today. '),
        `You practised ${plural(p.done_today, 'item')} today. Anything more is a bonus.`));
      parts.push(h('div', { class: 'stack' },
        h('button', { class: 'btn primary block', type: 'button', onclick: keepGoing },
          `Keep going (${EXTRA_N} more)`)));
    } else if (q.count) {
      const chips = [];
      if (p.reviews_left) chips.push(h('li', { class: 'chip' }, `${p.reviews_left} to review`));
      if (p.new_left) chips.push(h('li', { class: 'chip new' }, `${p.new_left} new`));
      parts.push(h('ul', { class: 'chips', 'aria-label': 'Today’s plan' }, chips));
      parts.push(h('button', { class: 'btn primary block', type: 'button', autofocus: true,
        onclick: () => start(q.items, false, q.goal) },
        p.done_today ? `Continue · ${q.count} left` : `Start · ${plural(q.count, 'item')}`));
    } else {
      parts.push(h('p', { class: 'note' }, 'Nothing to practise right now. Import some words on the PC first.'));
    }
    // Word trees (issue #36): diagrams, cards, review and quiz, saved in the same schedule.
    const trees = h('a', { class: 'module-link', href: 'trees/' },
      h('span', { class: 'module-icon', 'aria-hidden': 'true' }, '🌳'),
      h('span', {}, h('b', {}, 'Word trees'), h('small', {}, 'Verb prefixes as trees · review and quiz')),
      h('span', { class: 'module-go', 'aria-hidden': 'true' }, '→'));
    // Reader (issue #44): paste a text, tap words to translate and save them.
    const readerLink = h('a', { class: 'module-link', href: 'reader/' },
      h('span', { class: 'module-icon', 'aria-hidden': 'true' }, '📖'),
      h('span', {}, h('b', {}, 'Reader'), h('small', {}, ui('app_reader_subtitle', 'Paste a text · tap words to save them'))),
      h('span', { class: 'module-go', 'aria-hidden': 'true' }, '→'));
    // AI tutor (issue #45): a short chat that uses due and weak words.
    const tutorLink = h('a', { class: 'module-link', href: 'tutor/' },
      h('span', { class: 'module-icon', 'aria-hidden': 'true' }, '💬'),
      h('span', {}, h('b', {}, 'Tutor'), h('small', {}, ui('app_tutor_subtitle', 'Chat with your due and weak words'))),
      h('span', { class: 'module-go', 'aria-hidden': 'true' }, '→'));
    // The Reader (#115) and the tutor (#119) work in every language; the word trees are German only (#120).
    const links = langCode() === 'de' ? [tutorLink, trees, readerLink] : [tutorLink, readerLink];
    // Grammar (issue #104): one card that opens the hub of grammar topics.
    try {
      const g = await api(withLang('/grammar'));
      links.push(h('a', { class: 'module-link', href: '#grammar' },
        h('span', { class: 'module-icon', 'aria-hidden': 'true' }, '💡'),
        h('span', {}, h('b', {}, 'Grammar'), h('small', {}, grammarLine(g))),
        h('span', { class: 'module-go', 'aria-hidden': 'true' }, '→')));
    } catch (e) { /* the grammar topics are optional on this screen */ }
    show(h('div', { class: 'card' }, parts), ...links);
  }

  function grammarLine(g) {
    if (!g.topics) return 'Topics coming soon';
    const topics = plural(g.topics, 'topic');
    if (g.due) return `${topics} · ${g.due} ready to review`;
    if (g.practised) return `${topics} · ${g.practised} of ${g.exercises} exercises practised`;
    return `${topics} · read, then practise`;
  }

  // Grammar hub (issue #104): the topics by level (A1 to B2) and group.
  async function grammarHub() {
    show(h('p', { class: 'loading' }, 'Loading grammar topics…'));
    let g;
    try {
      g = await api(withLang('/grammar'));
    } catch (e) {
      return showError(e.message, grammarHub);
    }
    const head = h('div', { class: 'card' },
      h('h1', { class: 'hello' }, 'Grammar'),
      h('p', { class: 'date' }, `${LANG ? LANG.name + ' · ' : ''}Read a topic, then practise it. `
        + 'Practised exercises come back in your daily reviews.'),
      h('button', { class: 'btn block', type: 'button', onclick: goHome }, '← Today'));
    const levels = g.levels.map((lv) => {
      const kids = [h('div', { class: 'level-top' },
        h('b', {}, lv.level),
        lv.topics ? h('span', { class: 'level-xp' }, levelLine(lv)) : null)];
      if (!lv.topics) {
        kids.push(h('p', { class: 'muted hub-soon' }, 'Coming soon.'));
      } else {
        kids.push(h('div', { class: 'level-bar', role: 'progressbar',
          'aria-label': `${lv.level}: exercises practised`, 'aria-valuemin': '0',
          'aria-valuemax': String(lv.exercises), 'aria-valuenow': String(lv.practised) },
          h('span', { style: `width:${(lv.exercises ? (100 * lv.practised) / lv.exercises : 0).toFixed(1)}%` })));
        lv.groups.forEach((gr) => {
          kids.push(h('h2', { class: 'hub-group' }, gr.name));
          gr.topics.forEach((t) => kids.push(h('a', { class: 'module-link', href: `explainers/${t.slug}` },
            h('span', { class: 'module-icon', 'aria-hidden': 'true' }, '💡'),
            h('span', {}, h('b', {}, t.title), h('small', {}, explainerLine(t))),
            h('span', { class: 'module-go', 'aria-hidden': 'true' }, '→'))));
        });
      }
      return h('section', { class: 'hub-level', 'aria-label': `Level ${lv.level}` }, kids);
    });
    show(head, ...levels);
  }

  function levelLine(lv) {
    const known = lv.known ? ` · ${lv.known} known` : '';
    return `${plural(lv.topics, 'topic')} · ${lv.practised} of ${lv.exercises} practised${known}`;
  }

  function goHome() {
    if (location.hash) history.replaceState(null, '', location.pathname + location.search);
    home();
  }

  function explainerLine(e) {
    if (e.due) return `Explainer + exercises · ${e.due} due for review`;
    if (e.practised) return `Explainer + exercises · ${e.practised} of ${e.exercises} practised`;
    return `Explainer + ${e.exercises} exercises`;
  }

  async function practiseExplainer(slug) {
    show(h('p', { class: 'loading' }, 'Picking exercises…'));
    let set;
    try {
      set = await api(`/explainers/${encodeURIComponent(slug)}/exercises`);
    } catch (e) {
      return showError(e.message, () => practiseExplainer(slug));
    }
    if (!set.count) return home();
    start(set.items, false, set.goal, { slug: set.slug, title: set.title });
  }

  // Contrast cards just saved in the tutor (issue #45): practise them now.
  async function practiseCards(ids) {
    show(h('p', { class: 'loading' }, 'Getting your cards…'));
    let items;
    try {
      items = await fetch(withLang(`/tutor/cards?ids=${encodeURIComponent(ids)}`)).then((r) => {
        if (!r.ok) throw new Error(`Server error ${r.status}`);
        return r.json();
      });
    } catch (e) {
      return showError(e.message, () => practiseCards(ids));
    }
    if (!items.length) return home();
    start(items, false, null, null, true);
  }

  async function keepGoing() {
    show(h('p', { class: 'loading' }, 'Picking a few more…'));
    let q;
    try {
      q = await api(withLang(`/queue?extra=true&n=${EXTRA_N}`));
    } catch (e) {
      return showError(e.message, keepGoing);
    }
    if (!q.count) return home();
    start(q.items, true, q.goal);
  }

  function start(items, extra, goal, explainer, cards) {
    Object.assign(S, { items, i: 0, results: [], extra, busy: false, goal: goal || null,
      sessionId: newSessionId(), explainer: explainer || null, cards: !!cards });
    question();
  }

  function sessionTop() {
    const n = S.items.length;
    return h('div', { class: 'session-top' },
      h('button', { class: 'icon-btn close-btn', type: 'button', 'aria-label': 'End session',
        title: 'End session', onclick: () => (S.results.length ? summary() : home()) },
        '✕'),
      h('div', { class: 'bar', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': String(n),
        'aria-valuenow': String(S.i) },
        h('span', { style: `width:${(S.i / n) * 100}%` })),
      h('span', { class: 'count' }, `${Math.min(S.i + 1, n)} / ${n}`),
      S.goal ? h('span', { class: `goal-pill${S.goal.met ? ' met' : ''}`,
        title: 'Daily goal', 'aria-label': `Daily goal ${S.goal.done} of ${S.goal.goal}` },
        `🎯 ${S.goal.done}/${S.goal.goal}`) : null,
    );
  }

  function question() {
    const it = S.items[S.i];
    const { nodes, hint } = promptParts(it.prompt);
    const isMcq = Array.isArray(it.choices) && it.choices.length;
    const tags = [h('span', { class: 'tag' }, it.topic || DRILL_LABEL[it.drill_type] || 'Drill')];
    if (it.box === null) tags.push(h('span', { class: 'tag new' }, it.topic ? 'New' : 'New word'));

    const card = h('div', { class: 'card' },
      h('div', { class: 'tags' }, tags),
      h('p', { class: 'prompt', lang: EN_PROMPT.has(it.drill_type) ? 'en' : 'de' }, nodes),
      hint ? h('p', { class: 'hint' }, hint) : null,
      it.help ? h('p', { class: 'hint' }, it.help) : null,
    );

    let focusEl;
    if (isMcq) {
      const opts = it.choices.map((c, k) => h('button', {
        class: 'opt', type: 'button', 'data-choice': c, onclick: () => submit(c),
      }, h('span', { class: 'k' }, String(k + 1)), h('span', { class: 't', lang: langCode() }, c)));
      card.append(h('div', { class: 'options' }, opts));
    } else {
      const input = h('input', {
        class: 'answer', type: 'text', name: 'answer', lang: langCode(), autocomplete: 'off',
        autocapitalize: 'off', autocorrect: 'off', spellcheck: false, enterkeyhint: 'done',
        'aria-label': 'Your answer',
        placeholder: PLACEHOLDER[it.drill_type] || ui('app_type_placeholder', 'Type your answer…'),
      });
      const keys = (LANG ? LANG.accent_keys : []).map((ch) => h('button', {
        class: 'key', type: 'button', tabindex: '-1', 'aria-label': `Insert ${ch}`,
        onmousedown: (e) => e.preventDefault(),          // keep the keyboard open
        onclick: () => insertAtCaret(input, ch),
      }, ch));
      const form = h('form', {
        class: 'answer-form', onsubmit: (e) => { e.preventDefault(); submit(input.value); },
      },
        input,
        h('div', { class: 'keys' }, keys),
        h('div', { class: 'form-row' },
          h('button', { class: 'btn ghost', type: 'button', onclick: () => submit('') }, 'Don’t know'),
          h('button', { class: 'btn primary', type: 'submit' }, 'Check')),
      );
      card.append(form);
      focusEl = input;
    }
    card.append(h('div', { class: 'slot' }));
    show(sessionTop(), card);
    if (focusEl) focusEl.focus();
    S.shownAt = performance.now();
  }

  function insertAtCaret(input, ch) {
    const a = input.selectionStart ?? input.value.length;
    const b = input.selectionEnd ?? input.value.length;
    input.value = input.value.slice(0, a) + ch + input.value.slice(b);
    input.setSelectionRange(a + ch.length, a + ch.length);
    input.focus();
  }

  async function submit(answer) {
    if (S.busy) return;
    S.busy = true;
    const it = S.items[S.i];
    const latency = Math.round(performance.now() - S.shownAt);
    const controls = app.querySelectorAll('.card button, .card input');
    controls.forEach((c) => { c.disabled = true; });
    const slot = app.querySelector('.slot');
    slot.replaceChildren();
    let res;
    try {
      res = it.exercise_id && S.explainer
        ? await api(`/explainers/${encodeURIComponent(S.explainer.slug)}/answers`, {
          exercise_id: it.exercise_id, prompt: it.prompt,
          answer, latency_ms: latency, session_id: S.sessionId,
        })
        : await api('/answers', {
          vocab_id: it.vocab_id, drill_type: it.drill_type, prompt: it.prompt,
          answer, latency_ms: latency, session_id: S.sessionId,
          // Tutor cards are German whatever the switch says; their own language counts.
          ...(S.cards ? {} : { lang: langCode() }),
        });
    } catch (e) {
      controls.forEach((c) => { c.disabled = false; });
      S.busy = false;
      slot.replaceChildren(h('p', { class: 'error', role: 'alert' },
        `Couldn’t save the answer (${e.message}). Check the connection and try again.`));
      return;
    }
    S.results.push(res);
    if (res.goal) {
      S.goal = { goal: res.goal.goal, done: res.goal.done, met: res.goal.met };
      const pill = app.querySelector('.goal-pill');
      if (pill) {
        pill.textContent = `🎯 ${S.goal.done}/${S.goal.goal}`;
        pill.classList.toggle('met', S.goal.met);
      }
    }
    feedback(it, answer, res, slot);
  }

  // Audio (issues #105, #132): the server reads the item or its example aloud
  // in the item's language, German and French alike (an MP3 made the first
  // time someone taps 🔊, then kept).  Grammar exercises and contrast cards
  // get no button: their item is a whole exercise, not a word to read.
  const NO_AUDIO = new Set(['grammar_form', 'grammar_choice', 'contrast']);
  let playing = null;
  function listenButton(it, kind) {
    if (!it.vocab_id || NO_AUDIO.has(it.drill_type)) return null;
    const label = kind === 'word' ? 'Listen to the word' : 'Listen to the sentence';
    const btn = h('button', { class: 'listen', type: 'button', 'aria-label': label, title: label }, '🔊');
    btn.addEventListener('click', () => {
      if (playing) playing.pause();
      const a = new Audio(`/audio/${it.vocab_id}?kind=${kind}`);
      playing = a;
      btn.classList.add('on');
      a.addEventListener('ended', () => btn.classList.remove('on'));
      a.play().catch(() => {
        btn.classList.remove('on');
        btn.classList.add('off');
        btn.title = 'Audio isn’t available right now';
      });
    });
    return btn;
  }

  function feedback(it, answer, res, slot) {
    const near = !res.correct && /\bnear_miss\b/.test(res.error_tags);
    const kind = res.correct ? 'ok' : near ? 'close' : 'no';
    // A contrast card's note is its explanation (issue #45), not a slip.
    const slip = res.drill_type === 'contrast' ? /\b(typo|umlaut)\b/.test(res.error_tags) : !!res.note;
    const verdict = res.correct ? (slip ? ui('app_correct_slip', 'Correct, nearly perfect') : ui('app_correct', 'Correct!'))
      : near ? 'Almost' : 'Not quite';

    // MCQ: mark the right and the chosen option.
    app.querySelectorAll('.opt').forEach((o) => {
      const c = o.dataset.choice;
      if (c === res.expected) o.classList.add('correct');
      else if (c === answer) o.classList.add('wrong');
      else o.classList.add('faded');
    });

    const isMcq = Array.isArray(it.choices) && it.choices.length;
    const fb = h('div', { class: `feedback ${kind}`, role: 'status' },
      h('p', { class: 'verdict' }, res.correct ? '✓ ' : '✗ ', verdict,
        res.xp && res.xp.earned ? h('span', { class: 'xp-gain' }, `+${res.xp.earned} XP`) : null),
      res.xp && res.xp.level_up ? h('p', { class: 'level-up' },
        `🎉 Level up! You reached Level ${res.xp.level_up}.`) : null,
      res.goal && res.goal.just_met ? h('p', { class: 'goal-up' },
        '🎯 Daily goal reached!',
        res.goal.freeze_earned ? ' 🧊 You earned a streak freeze.' : '') : null,
      h('p', { class: 'expected', lang: langCode() }, res.expected, listenButton(it, 'word')),
      !res.correct && !isMcq
        ? h('p', { class: 'yours' }, answer.trim() ? ['You wrote: ', h('s', { lang: langCode() }, answer.trim())] : 'No answer given.')
        : null,
      res.note ? h('p', { class: 'flag' }, res.note) : null,
      res.example ? h('div', { class: 'example' },
        h('p', { class: 'de', lang: langCode() }, res.example.de, listenButton(it, 'sentence')),
        res.example.en ? h('p', { class: 'en' }, res.example.en) : null) : null,
      h('p', { class: 'review-label' }, res.review.label),
    );
    const last = S.i + 1 >= S.items.length;
    const next = h('button', { class: 'btn primary block next', type: 'button',
      onclick: () => { S.i += 1; S.busy = false; last ? summary() : question(); } },
      last ? 'Finish' : 'Continue');
    slot.replaceChildren(fb, next);
    const bar = app.querySelector('.bar > span');
    if (bar) bar.style.width = `${((S.i + 1) / S.items.length) * 100}%`;
    next.focus({ preventScroll: true });
    fb.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  async function summary() {
    const n = S.results.length;
    const ok = S.results.filter((r) => r.correct).length;
    show(h('p', { class: 'loading' }, 'Saving…'));
    let q = null;
    let sess = null;
    try { q = await api(withLang('/queue')); } catch (e) { /* summary still useful offline */ }
    try { sess = await api(withLang(`/sessions/${encodeURIComponent(S.sessionId)}`)); } catch (e) { /* optional */ }
    const parts = [
      h('p', { class: 'muted' }, S.explainer ? `${S.explainer.title} · exercises done`
        : S.cards ? 'More natural · cards done' : S.extra ? 'Bonus round done' : 'Session done'),
      h('p', { class: 'big' }, `${ok} / ${n}`),
      h('p', { class: 'muted' }, `correct${n - ok ? ` · ${plural(n - ok, S.explainer ? 'exercise' : 'word')} to see again soon` : ''}`),
    ];
    // Accuracy vs. the previous session (issue #17); neutral colours only.
    if (sess && sess.comparable) {     // fewer than 3 answers: not compared
      parts.push(h('p', { class: `delta ${sess.direction}` },
        `${sess.accuracy}% · vs. last session: ${sess.label.replace(/\s+/g, ' ')}`));
    }
    const earned = S.results.reduce((sum, r) => sum + ((r.xp && r.xp.earned) || 0), 0);
    const levelUp = Math.max(0, ...S.results.map((r) => (r.xp && r.xp.level_up) || 0));
    if (earned) parts.push(h('p', { class: 'xp-session' }, `+${fmtXp(earned)} XP this session`));
    if (levelUp) parts.push(h('p', { class: 'level-up' }, `🎉 Level up! You reached Level ${levelUp}.`));
    if (q && q.streak) parts.push(streakLine(q.streak));
    if (q && q.goal) parts.push(goalLine(q.goal, q.streak));
    if (q && q.xp) parts.push(levelRow(q.xp));
    const actions = [];
    if (S.explainer) {
      const ex = S.explainer;
      parts.push(h('p', { class: 'note' }, 'These exercises are now in your reviews and come back with today’s plan when they are due.'));
      actions.push(h('a', { class: 'btn block', href: `explainers/${ex.slug}` }, `Back to ${ex.title}`));
    }
    if (S.cards) {
      parts.push(h('p', { class: 'note' }, 'These cards are now in your reviews and come back with today’s plan when they are due.'));
      actions.push(h('a', { class: 'btn block', href: 'tutor/' }, 'Back to the tutor'));
    }
    if (q && q.plan.done_for_today) {
      parts.push(h('p', { class: 'note done' }, h('b', {}, 'Done for today. '),
        `${plural(q.plan.done_today, 'item')} practised. Anything more is a bonus.`));
      actions.push(h('button', { class: 'btn primary block', type: 'button', onclick: keepGoing },
        `Keep going (${EXTRA_N} more)`));
    } else if (q && q.count) {
      actions.push(h('button', { class: 'btn primary block', type: 'button',
        onclick: () => start(q.items, false, q.goal) }, `Continue today’s plan · ${q.count} left`));
    }
    actions.push(h('button', { class: 'btn block', type: 'button', onclick: home }, 'Back to today'));
    show(h('div', { class: 'card center' }, parts, h('div', { class: 'stack' }, actions)));
    const first = app.querySelector('.btn');
    if (first) first.focus({ preventScroll: true });
  }

  // ───────────── Keyboard (desktop nicety) ─────────────
  document.addEventListener('keydown', (e) => {
    if (e.target instanceof HTMLInputElement || e.altKey || e.ctrlKey || e.metaKey) return;
    const k = Number(e.key);
    if (k >= 1 && k <= 4) {
      const opt = app.querySelectorAll('.opt')[k - 1];
      if (opt && !opt.disabled) opt.click();
    }
  });

  // ───────────── Theme ─────────────
  const THEME_BG = { light: '#f7f3ec', dark: '#15130f' };
  const darkMQ = window.matchMedia('(prefers-color-scheme: dark)');
  const effectiveTheme = () =>
    document.documentElement.getAttribute('data-theme') || (darkMQ.matches ? 'dark' : 'light');

  function paintThemeColor() {
    if (!document.documentElement.getAttribute('data-theme')) return;   // media metas handle "auto"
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

  // ───────────── Offline app shell ─────────────
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('sw.js').catch(() => { /* http on a LAN IP: no SW */ });
    });
  }

  document.querySelector('.brand').addEventListener('click', (e) => {
    e.preventDefault();
    if (!S.busy) goHome();
  });

  // The explainer pages' Practise button opens #practice=<slug> (issue #42),
  // the tutor's "Practise them now" #cards=<ids> (issue #45).  #grammar is
  // the Grammar hub (issue #104); the explainer pages link back to it.
  async function route() {
    try { await loadLanguage(); } catch (e) { /* home() shows the error; drills still work */ }
    if (location.hash === '#grammar') return grammarHub();
    const m = /^#practice=([\w-]+)$/.exec(location.hash);
    const c = /^#cards=(\d+(?:,\d+)*)$/.exec(location.hash);
    if (!m && !c) return home();
    history.replaceState(null, '', location.pathname + location.search);   // reload → today
    return m ? practiseExplainer(m[1]) : practiseCards(c[1]);
  }
  window.addEventListener('hashchange', route);
  route();
})();
