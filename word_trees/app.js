/* Wortbäume — German verb trees. Vanilla JS, no build step. */
(() => {
  'use strict';

  const TREES = window.WORD_TREES || [];
  const PREFIXES = window.PREFIXES || {};
  const $app = document.getElementById('app');

  // ───────────── Data prep ─────────────
  const ALL = [];
  TREES.forEach((t) => {
    t.branches.forEach((b) => {
      b.root = t;
      b.key = `${t.id}/${b.word}`;
      ALL.push(b);
    });
  });
  const LEVELS = { A1: 1, A2: 2, B1: 3, B2: 4, C1: 5 };
  const TYPE_LABEL = { sep: 'separable', insep: 'inseparable', both: 'sep. or insep.' };

  // ───────────── Storage (best effort) ─────────────
  const store = {
    get(k, d) {
      try { const v = localStorage.getItem('wb.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; }
    },
    set(k, v) {
      try { localStorage.setItem('wb.' + k, JSON.stringify(v)); } catch (e) { /* ignore */ }
    },
  };
  const prefs = Object.assign({ hide: false, level: 'all', bonus: true, theme: null, quizMode: 'mix', newPerDay: 10 }, store.get('prefs', {}));
  const savePrefs = () => store.set('prefs', prefs);

  // ───────────── Where progress lives (issue #36) ─────────────
  // Inside the phone app (served by the practice API at /app/trees/) progress is the
  // shared review schedule in the database: it is loaded from GET /word-trees/progress
  // and every answer, intro and status change is sent to the API. Opened on its own
  // (file:// or a static server) the app keeps using this browser's localStorage.
  const API = /\/app\/trees\//.test(location.pathname);
  const BY_WORD = new Map(ALL.map((b) => [b.word, b]));
  let progress = API ? {} : store.get('progress', {});
  const saveProgress = () => { if (!API) store.set('progress', progress); };

  // ───────────── Spaced repetition (Leitner boxes) ─────────────
  // progress[key] = { box, due, intro, seen, lapses, last }
  //   box 0 = (re)learning, due today. Each correct answer on a due word moves it up one box.
  //   due / intro / last are local day numbers (see today()).
  const INTERVALS = [0, 1, 3, 7, 16, 35, 80]; // days until next review, per box
  const KNOWN_BOX = 3; // a word counts as "known" once it has survived a 7-day gap
  let dayOffset = 0; // API mode: the server's "today" wins over this device's clock
  const localDay = () => { const d = new Date(); return Math.floor((d.getTime() - d.getTimezoneOffset() * 60000) / 864e5); };
  const today = () => localDay() + dayOffset;

  // Upgrade progress saved by the first version ({ s: 'known' | 'learning', streak }).
  function upgradeOld(obj) {
    let changed = false;
    const t = today();
    Object.keys(obj).forEach((k) => {
      const p = obj[k];
      if (!p || p.box !== undefined) return;
      obj[k] = p.s === 'known'
        ? { box: KNOWN_BOX, due: t + 1 + Math.floor(Math.random() * 7), seen: 1, lapses: 0 }
        : { box: 0, due: t, seen: 1, lapses: 0 };
      changed = true;
    });
    return changed;
  }
  if (!API && upgradeOld(progress)) saveProgress();

  // ───────────── API (phone app mode) ─────────────
  const newSessionId = () => `t${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
  let toastTimer = null;
  function toast(msg) {
    let el = document.getElementById('wt-toast');
    if (!el) { el = document.createElement('div'); el.id = 'wt-toast'; el.className = 'wt-toast'; el.setAttribute('role', 'status'); document.body.append(el); }
    el.textContent = msg; el.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.hidden = true; }, 5000);
  }
  async function apiCall(path, body) {
    const opts = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    const r = await fetch(path, opts);
    if (!r.ok) throw new Error(`${r.status} ${(await r.text()).slice(0, 160)}`);
    return r.json();
  }
  // Send a change; the server's state for that verb replaces the local guess.
  async function sync(path, body, b) {
    if (!API) return;
    try {
      const res = await apiCall(path, body);
      if (res.state) progress[b.key] = res.state; else delete progress[b.key];
      updateBadge();
    } catch (e) {
      toast(`Couldn’t save to the practice database (${e.message}). Check the connection.`);
    }
  }
  async function loadServerProgress() {
    const res = await apiCall('/word-trees/progress');
    dayOffset = res.today - localDay();
    progress = {};
    Object.entries(res.progress).forEach(([word, p]) => { const b = BY_WORD.get(word); if (b) progress[b.key] = p; });
  }
  // Browser progress keyed by app key -> keyed by verb, as the API expects.
  const byWord = (obj) => Object.fromEntries(Object.entries(obj).map(([k, p]) => [k.slice(k.indexOf('/') + 1), p]));

  function status(b) {
    const p = progress[b.key];
    if (!p) return 'new';
    return p.box >= KNOWN_BOX ? 'known' : 'learning';
  }
  const isDue = (b) => !!progress[b.key] && progress[b.key].due <= today();

  // Manual marking from the cards ("I know this" / "Still learning" / back to new).
  function setStatus(b, s) {
    const t = today();
    if (s === 'new') delete progress[b.key];
    else {
      const p = progress[b.key] || { box: 0, due: t, seen: 0, lapses: 0 };
      if (s === 'known') { p.box = Math.max(p.box, KNOWN_BOX); p.due = t + INTERVALS[p.box]; }
      else { p.box = 0; p.due = t; }
      progress[b.key] = p;
    }
    saveProgress();
    sync('/word-trees/status', { word: b.word, status: s }, b);
  }

  // Every quiz / review answer goes through here. Correct answers only move a word up
  // when it is new or due, so practising the same word repeatedly can't inflate its interval.
  // In the phone app the answer is also saved in the database (`info`: kind, prompt, answer,
  // latency, session), and the server's state replaces this local one.
  function recordAnswer(b, ok, info) {
    if (API && info) {
      sync('/word-trees/answers', {
        word: b.word, kind: info.kind, correct: ok, prompt: info.prompt.slice(0, 500),
        answer: info.answer.slice(0, 300), latency_ms: info.latency, session_id: info.session,
      }, b);
    }
    const t = today();
    const fresh = !progress[b.key];
    const p = progress[b.key] || { box: 0, due: t, seen: 0, lapses: 0 };
    p.seen = (p.seen || 0) + 1;
    p.last = t;
    if (!ok) {
      if (p.box > 0) p.lapses = (p.lapses || 0) + 1;
      p.box = 0;
      p.due = t;
    } else if (fresh || p.due <= t) {
      p.box = Math.min(INTERVALS.length - 1, p.box + 1);
      p.due = t + INTERVALS[p.box];
    }
    progress[b.key] = p;
    saveProgress();
    return p;
  }

  // Record that a new word was introduced today (counts toward the daily new-word limit).
  function introduce(b) {
    if (progress[b.key]) return;
    const t = today();
    progress[b.key] = { box: 0, due: t, intro: t, seen: 0, lapses: 0 };
    saveProgress();
    sync('/word-trees/intro', { word: b.word }, b);
  }

  function dueWords() {
    return ALL.filter(isDue).sort((a, b) => progress[a.key].due - progress[b.key].due || progress[a.key].box - progress[b.key].box);
  }
  function newWordsToday() {
    const t = today();
    const introduced = ALL.filter((b) => progress[b.key] && progress[b.key].intro === t).length;
    const room = Math.max(0, prefs.newPerDay - introduced);
    // Easier levels first; within a level, interleave the trees so you meet several roots at once.
    return ALL.filter((b) => !progress[b.key] && visible(b))
      .map((b) => ({ b, k: [LEVELS[b.level], b.root.branches.indexOf(b), TREES.indexOf(b.root)] }))
      .sort((x, y) => x.k[0] - y.k[0] || x.k[1] - y.k[1] || x.k[2] - y.k[2])
      .slice(0, room)
      .map((x) => x.b);
  }
  const reviewCount = () => dueWords().length + newWordsToday().length;

  function dueLabel(b) {
    const p = progress[b.key];
    if (!p) return 'not started';
    const d = p.due - today();
    if (d <= 0) return 'due today';
    if (d === 1) return 'tomorrow';
    if (d < 14) return `in ${d} days`;
    if (d < 60) return `in ${Math.round(d / 7)} weeks`;
    return `in ${Math.round(d / 30)} months`;
  }

  const knownCount = (list) => list.filter((b) => status(b) === 'known').length;

  // ───────────── Helpers ─────────────
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const norm = (s) => String(s).toLowerCase().replace(/ß/g, 'ss').normalize('NFD').replace(/[̀-ͯ]/g, '');
  const shuffle = (arr) => {
    const a = arr.slice();
    for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
    return a;
  };
  const plain = (s) => s.replace(/[{}]/g, '');

  function levelOK(b) {
    const lv = prefs.level;
    if (lv === 'all') return true;
    if (lv === 'A') return LEVELS[b.level] <= 2;
    return b.level === lv;
  }
  const bonusOK = (b) => prefs.bonus || !b.extra;
  const visible = (b) => levelOK(b) && bonusOK(b);

  const ICON = {
    speak: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9v6h4l5 4V5L7 9H3zm13.5 3a4.5 4.5 0 0 0-2.5-4v8a4.5 4.5 0 0 0 2.5-4zM14 3.2v2.1a7 7 0 0 1 0 13.4v2.1a9 9 0 0 0 0-17.6z"/></svg>',
    chev: '<svg class="chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M7.4 8.6 12 13.2l4.6-4.6L18 10l-6 6-6-6z"/></svg>',
    search: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15.5 14h-.8l-.3-.3A6.5 6.5 0 1 0 9.5 16a6.5 6.5 0 0 0 4.2-1.6l.3.3v.8l5 5 1.5-1.5-5-5zm-6 0A4.5 4.5 0 1 1 14 9.5 4.5 4.5 0 0 1 9.5 14z"/></svg>',
    eye: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5C6.5 5 2.7 9.3 1.5 12c1.2 2.7 5 7 10.5 7s9.3-4.3 10.5-7C21.3 9.3 17.5 5 12 5zm0 11.5a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9zm0-7a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z"/></svg>',
    quiz: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 18h2v-2h-2v2zm1-16a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16zm0-14a4 4 0 0 0-4 4h2a2 2 0 1 1 4 0c0 2-3 1.75-3 5h2c0-2.25 3-2.5 3-5a4 4 0 0 0-4-4z"/></svg>',
  };

  // Pre-generated German audio (audio/manifest.js, made by `python cli.py word-tree-audio`).
  const AUDIO = window.WT_AUDIO || {};
  const audioCls = (text) => (AUDIO[text] ? '' : ' no-audio');

  const speakBtn = (text, label) =>
    `<button type="button" class="speak${audioCls(plain(text))}" data-speak="${esc(plain(text))}" aria-label="${esc(label || 'Pronounce ' + plain(text))}" title="Listen">${ICON.speak}</button>`;

  function wordHTML(b) {
    const stem = b.word.slice(b.prefix.length);
    return `${b.refl ? '<span class="refl">sich </span>' : ''}<span class="pfx">${esc(b.prefix)}</span><span class="stem">${esc(stem)}</span>`;
  }
  const sayWord = (b) => (b.refl ? 'sich ' : '') + b.word;

  function stressHTML(b) {
    const stem = b.word.slice(b.prefix.length);
    const sepForm = `<b>${esc(b.prefix.toUpperCase())}</b>·${esc(stem)}`;
    const insepForm = `${esc(b.prefix)}·<b>${esc(stem.toUpperCase())}</b>`;
    if (b.type === 'sep') return sepForm;
    if (b.type === 'insep') return insepForm;
    return `${sepForm} <span style="color:var(--ink-3)">or</span> ${insepForm}`;
  }

  const exampleHTML = (de, gap) =>
    esc(de).replace(/\{([^}]+)\}/g, (_, w) => (gap ? `<span class="gap">${esc(w)}</span>` : `<mark>${w}</mark>`));

  function typeHint(b) {
    if (b.type === 'sep') return 'Prefix splits off and goes to the end; ge- goes in the middle.';
    if (b.type === 'insep') return 'Prefix stays attached; no ge- in the Perfekt.';
    return 'Meaning changes with stress: stressed prefix = separable.';
  }

  // ───────────── Speech ─────────────
  // Order: pre-generated audio file → a German browser voice → a notice saying how
  // to install one. Never a non-German voice: the browser's fallback (often an
  // English voice) would read German as English and teach wrong pronunciation.
  const canSynth = 'speechSynthesis' in window;
  let deVoice = null;
  let voicesKnown = !canSynth;
  const isGerman = (v) => /^de([-_]|$)/i.test(v.lang);
  const voiceScore = (v) => (/natural|neural/i.test(v.name) ? 4 : 0)
    + (/google|online/i.test(v.name) || !v.localService ? 2 : 0)
    + (/^de[-_]DE$/i.test(v.lang) ? 1 : 0);
  function pickVoice() {
    const vs = speechSynthesis.getVoices();
    if (vs.length) voicesKnown = true;
    deVoice = vs.filter(isGerman).sort((a, b) => voiceScore(b) - voiceScore(a))[0] || null;
    document.body.classList.toggle('no-de-voice', voicesKnown && !deVoice);
  }
  if (canSynth) { pickVoice(); speechSynthesis.addEventListener('voiceschanged', pickVoice); }
  else document.body.classList.add('no-de-voice');

  // Some browsers fill the voice list in late; wait briefly before deciding there is none.
  function voicesLoaded() {
    if (voicesKnown) return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => { pickVoice(); voicesKnown = true; resolve(); };
      speechSynthesis.addEventListener('voiceschanged', done, { once: true });
      setTimeout(done, 1500);
    });
  }

  let player = null;
  let speakSeq = 0;
  function stopSpeech() {
    speakSeq++;
    if (player) { player.pause(); player = null; }
    if (canSynth) speechSynthesis.cancel();
  }

  async function speak(text) {
    stopSpeech();
    const seq = speakSeq;
    const file = AUDIO[text];
    if (file) {
      const a = new Audio('audio/' + file);
      player = a;
      try { await a.play(); return; } catch (e) { if (seq !== speakSeq) return; }
    }
    await voicesLoaded();
    if (seq !== speakSeq) return;
    if (!deVoice) { showVoiceHelp(); return; }
    const u = new SpeechSynthesisUtterance(text);
    u.voice = deVoice;
    u.lang = deVoice.lang;
    u.rate = 0.9;
    speechSynthesis.speak(u);
  }

  let helpEl = null;
  function showVoiceHelp() {
    if (helpEl) { helpEl.classList.remove('shake'); void helpEl.offsetWidth; helpEl.classList.add('shake'); return; }
    const android = /android/i.test(navigator.userAgent);
    const steps = [
      '<li><b>Windows:</b> Settings → Time &amp; language → Speech → Add voices → <i>Deutsch (Deutschland)</i>, then reload.</li>',
      '<li><b>Android:</b> Settings → Text-to-speech → Google engine → Install voice data → <i>Deutsch</i>.</li>',
      '<li>Or open this page in <b>Edge</b> or <b>Chrome</b>, which include German voices.</li>',
    ];
    if (android) steps.unshift(steps.splice(1, 1)[0]);
    helpEl = document.createElement('div');
    helpEl.className = 'voice-help';
    helpEl.setAttribute('role', 'alertdialog');
    helpEl.setAttribute('aria-labelledby', 'voice-help-title');
    helpEl.innerHTML = `
      <button type="button" class="voice-help-x" aria-label="Close">×</button>
      <p id="voice-help-title"><b>No German voice for this one.</b> This browser has no German voice, and
      playing it in another language would teach the wrong pronunciation. To hear every word:</p>
      <ul>${steps.join('')}</ul>`;
    const close = () => { helpEl.remove(); helpEl = null; document.removeEventListener('keydown', onKey, true); };
    const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
    helpEl.querySelector('.voice-help-x').addEventListener('click', close);
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(helpEl);
    helpEl.querySelector('.voice-help-x').focus();
  }

  // ───────────── Theme ─────────────
  document.getElementById('theme-toggle').addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme')
      || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
    prefs.theme = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', prefs.theme);
    savePrefs();
  });

  // ───────────── Router ─────────────
  let cleanup = null;
  function route() {
    if (cleanup) { cleanup(); cleanup = null; }
    stopSpeech();
    const raw = location.hash.replace(/^#\/?/, '');
    const [path, query] = raw.split('?');
    const params = new URLSearchParams(query || '');
    const parts = path.split('/').map(decodeURIComponent);
    let nav = 'index';
    if (parts[0] === 'w' && parts[1]) { renderTree(parts[1], params.get('f')); nav = ''; }
    else if (parts[0] === 'd' && parts[1]) { renderDiagram(parts[1]); nav = 'diagram'; }
    else if (parts[0] === 'p' && parts[1]) { renderPrefix(parts[1]); nav = 'prefixes'; }
    else if (parts[0] === 'prefixes') { renderPrefixGuide(); nav = 'prefixes'; }
    else if (parts[0] === 'q') { renderQuiz(parts[1] || 'all'); nav = 'quiz'; }
    else if (parts[0] === 'review') { renderReview(); nav = 'review'; }
    else renderIndex();
    document.querySelectorAll('[data-nav]').forEach((a) => a.classList.toggle('active', a.dataset.nav === nav));
    updateBadge();
    if (!params.get('f')) window.scrollTo(0, 0);
  }
  window.addEventListener('hashchange', route);

  // ───────────── Progress: where it is saved, moving it (issue #36) ─────────────
  // Standalone: progress lives in this browser; it can be downloaded as a file.
  // Phone app: progress is in the database; progress saved earlier in this browser
  // (localStorage) or in a downloaded file can be imported once, after a preview.
  function renderSyncPanel() {
    const box = document.getElementById('sync');
    if (!box) return;
    if (!API) {
      const n = Object.keys(progress).length;
      box.innerHTML = `<p class="section-title">Your progress</p>
        <p class="sync-text">Saved in this browser only (${n} verb${n === 1 ? '' : 's'} started). To move it into the
        practice app, download it here and import the file in the app’s word trees.</p>
        <p><button type="button" class="btn" id="sync-download"${n ? '' : ' disabled'}>Download progress file</button></p>`;
      const btn = document.getElementById('sync-download');
      if (btn) btn.addEventListener('click', downloadProgress);
      return;
    }
    const legacy = store.get('progress', null);
    const pending = legacy && Object.keys(legacy).length && !store.get('migrated', null);
    box.innerHTML = `<p class="section-title">Your progress</p>
      <p class="sync-text">Saved in your practice database, shared with today’s plan: answers here count for
      your streak, XP and daily goal.</p>
      ${pending ? `<div class="sync-note" id="sync-legacy">This browser also has word-tree progress saved
        earlier (${Object.keys(legacy).length} verbs). <button type="button" class="btn" id="sync-preview">Check what would be imported</button></div>` : ''}
      <p class="sync-file"><label class="btn">Import a progress file
        <input type="file" id="sync-file" accept="application/json,.json" hidden></label></p>
      <div id="sync-result"></div>`;
    const prev = document.getElementById('sync-preview');
    if (prev) prev.addEventListener('click', () => previewImport(legacy, true));
    document.getElementById('sync-file').addEventListener('change', async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      try {
        const data = JSON.parse(await f.text());
        previewImport(data.progress || data, false);
      } catch (err) {
        document.getElementById('sync-result').innerHTML = `<p class="sync-error">That file isn’t a word-tree progress file.</p>`;
      }
    });
  }

  function downloadProgress() {
    const body = JSON.stringify({ app: 'wortbaeume', exported: new Date().toISOString(), progress: byWord(progress) }, null, 1);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([body], { type: 'application/json' }));
    a.download = `wortbaeume-progress-${new Date().toISOString().slice(0, 10)}.json`;
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // Dry run first, then the import on a second click.
  async function previewImport(raw, fromThisBrowser) {
    const out = document.getElementById('sync-result');
    const copy = JSON.parse(JSON.stringify(raw || {}));
    upgradeOld(copy);
    const words = Object.keys(copy).some((k) => k.includes('/')) ? byWord(copy) : copy;
    let rep;
    try {
      rep = await apiCall('/word-trees/import', { progress: words, dry_run: true });
    } catch (e) {
      out.innerHTML = `<p class="sync-error">Couldn’t check the import (${esc(e.message)}).</p>`;
      return;
    }
    const n = rep.added + rep.updated;
    out.innerHTML = `<div class="sync-note">
      <p><strong>${n} verb${n === 1 ? '' : 's'} would be imported</strong>: ${rep.added} not started in the database yet,
      ${rep.updated} reviewed more recently in this progress. ${rep.kept} stay as they are (the database is as recent or newer).
      ${rep.unknown.length ? `${rep.unknown.length} unknown verb(s) are skipped.` : ''}
      No answers are added, so XP and streaks don’t change.</p>
      <p>${n ? `<button type="button" class="btn primary" id="sync-go">Import ${n} verb${n === 1 ? '' : 's'}</button>` : ''}
      <button type="button" class="btn" id="sync-cancel">${n ? 'Cancel' : 'OK'}</button></p></div>`;
    document.getElementById('sync-cancel').addEventListener('click', () => {
      if (!n && fromThisBrowser) store.set('migrated', new Date().toISOString());
      renderSyncPanel();
    });
    const go = document.getElementById('sync-go');
    if (go) go.addEventListener('click', async () => {
      go.disabled = true;
      try {
        const done = await apiCall('/word-trees/import', { progress: words, dry_run: false });
        if (fromThisBrowser) store.set('migrated', new Date().toISOString());
        await loadServerProgress();
        updateBadge(); updateIndex(); renderSyncPanel();
        document.getElementById('sync-result').innerHTML =
          `<p class="sync-done">Imported ${done.added + done.updated} verb(s).${fromThisBrowser ? ' The copy in this browser is kept but no longer used.' : ''}</p>`;
      } catch (e) {
        go.disabled = false;
        toast(`Import failed (${e.message}).`);
      }
    });
  }

  // ───────────── Index ─────────────
  let query = '';
  function renderIndex() {
    document.title = 'Wortbäume — German verb trees';
    const levels = [['all', 'All'], ['A', 'A1–A2'], ['B1', 'B1'], ['B2', 'B2'], ['C1', 'C1']];
    const nDue = dueWords().length;
    const nNew = newWordsToday().length;
    $app.innerHTML = `
      <section class="hero">
        <div>
          <p class="eyebrow">German verb trees · B1/B2 focus</p>
          <h1 class="h1">One root, many branches.</h1>
          <p class="lede">Pick a core verb and watch how each prefix bends its meaning. Learn the <em>logic</em> of the prefix once and you can decode dozens of verbs.</p>
        </div>
        <div class="hero-actions">
          <a class="btn" href="#/prefixes">Prefix guide</a>
          <a class="btn" href="#/q/all">${ICON.quiz} Practice quiz</a>
          <a class="btn primary" href="#/review">${nDue || nNew ? `Review · ${nDue} due${nNew ? ` + ${nNew} new` : ''}` : 'Review · all done ✓'}</a>
        </div>
      </section>

      <div class="toolbar" role="search">
        <label class="search">
          ${ICON.search}
          <input id="q" type="search" placeholder="Search German or English… (e.g. verstehen, escape, umzieh)" autocomplete="off" value="${esc(query)}" aria-label="Search words">
        </label>
        <div class="seg" role="group" aria-label="Filter by level">
          ${levels.map(([v, l]) => `<button type="button" data-level="${v}" aria-pressed="${prefs.level === v}">${l}</button>`).join('')}
        </div>
        <label class="toggle"><input type="checkbox" id="bonus" ${prefs.bonus ? 'checked' : ''}> Bonus words</label>
        <span class="stats" id="stats"></span>
      </div>

      <div id="results"></div>
      <div class="grid" id="grid"></div>
      <section class="sync-panel" id="sync"></section>
    `;
    renderSyncPanel();
    const input = document.getElementById('q');
    input.addEventListener('input', () => { query = input.value; updateIndex(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { const first = document.querySelector('#results a'); if (first) first.click(); }
      if (e.key === 'Escape') { input.value = ''; query = ''; updateIndex(); input.blur(); }
    });
    $app.querySelectorAll('[data-level]').forEach((btn) => btn.addEventListener('click', () => {
      prefs.level = btn.dataset.level; savePrefs();
      $app.querySelectorAll('[data-level]').forEach((x) => x.setAttribute('aria-pressed', x === btn));
      updateIndex();
    }));
    document.getElementById('bonus').addEventListener('change', (e) => { prefs.bonus = e.target.checked; savePrefs(); updateIndex(); });
    updateIndex();
  }

  function updateIndex() {
    const q = norm(query.trim());
    const res = document.getElementById('results');
    if (q) {
      const hits = ALL.filter((b) => bonusOK(b) && (
        norm(b.word).includes(q) || norm(b.en).includes(q) || b.more.some((m) => norm(m).includes(q))
      ));
      const rootHits = TREES.filter((t) => norm(t.verb).includes(q) || norm(t.en).includes(q));
      const rows = [
        ...rootHits.map((t) => `<li><a href="#/w/${t.id}"><span class="r-word">${esc(t.verb)}</span><span class="r-en">${esc(t.en)}</span><span class="r-root">root verb</span></a></li>`),
        ...hits.slice(0, 30).map((b) => `<li class="t-${b.type}"><a href="#/w/${b.root.id}?f=${encodeURIComponent(b.word)}"><span class="r-word">${wordHTML(b)}</span><span class="r-en">${esc(b.en)}</span><span class="r-root">${esc(b.root.verb)} · ${b.level}</span></a></li>`),
      ];
      res.innerHTML = `<p class="section-title">${rows.length ? rows.length + ' match' + (rows.length === 1 ? '' : 'es') : 'No matches'} for “${esc(query.trim())}”</p>${rows.length ? `<ul class="results">${rows.join('')}</ul>` : ''}`;
    } else res.innerHTML = '';

    const grid = document.getElementById('grid');
    grid.innerHTML = TREES.map((t) => {
      const kids = t.branches.filter(bonusOK);
      const k = knownCount(kids);
      return `
        <a class="tile" href="#/${prefs.view === 'w' ? 'w' : 'd'}/${t.id}">
          <div class="tile-head"><span class="tile-verb">${esc(t.verb)}</span><span class="tile-en">${esc(t.en)}</span></div>
          <ul class="tile-kids">
            ${kids.map((b) => `<li class="t-${b.type}${levelOK(b) ? '' : ' dim'}${status(b) === 'known' ? ' known' : ''}" title="${esc(b.en)} · ${b.level}">${wordHTML(b)}</li>`).join('')}
          </ul>
          <div class="tile-foot"><div class="bar"><span style="width:${kids.length ? (k / kids.length) * 100 : 0}%"></span></div>${k}/${kids.length} known</div>
        </a>`;
    }).join('');

    const vis = ALL.filter(bonusOK);
    document.getElementById('stats').textContent = `${TREES.length} roots · ${vis.length} verbs · ${knownCount(vis)} known · ${dueWords().length} due`;
  }

  // ───────────── Shared root-page chrome ─────────────
  const LEGEND = `
    <div class="legend" aria-label="Legend">
      <span class="t-sep"><i></i>separable · <em>Ich stehe … auf</em></span>
      <span class="t-insep"><i></i>inseparable · <em>Ich verstehe</em></span>
      <span class="t-both"><i></i>either (stress decides)</span>
    </div>`;

  function rootChrome(t, view) {
    const i = TREES.indexOf(t);
    const prev = TREES[(i - 1 + TREES.length) % TREES.length];
    const next = TREES[(i + 1) % TREES.length];
    return `
      <nav class="crumbs" aria-label="Breadcrumb">
        <a href="#/">All verbs</a><span>/</span><span>${esc(t.verb)}</span>
        <span class="spacer"></span>
        <span class="pager">
          <a class="btn small" href="#/${view}/${prev.id}" title="Previous (←)">← <span class="lbl">${esc(prev.verb)}</span></a>
          <a class="btn small" href="#/${view}/${next.id}" title="Next (→)"><span class="lbl">${esc(next.verb)}</span> →</a>
        </span>
      </nav>`;
  }

  const viewSwitch = (t, view) => `
    <div class="seg" role="group" aria-label="View (D)">
      <a href="#/d/${t.id}" aria-current="${view === 'd'}" title="Diagram view (D)">Diagram</a>
      <a href="#/w/${t.id}" aria-current="${view === 'w'}" title="Card view (D)">Cards</a>
    </div>`;

  const hideBtn = () =>
    `<button type="button" class="btn small" id="hide-toggle" aria-pressed="${prefs.hide}" title="Hide meanings (H)">${ICON.eye} Hide meanings</button>`;

  function rememberRoot(t, view) {
    prefs.lastRoot = t.id;
    prefs.view = view;
    savePrefs();
    updateDiagramNav();
  }
  function updateBadge() {
    const el = document.getElementById('due-badge');
    if (!el) return;
    const n = reviewCount();
    el.textContent = n > 99 ? '99+' : n;
    el.hidden = !n;
  }
  function updateDiagramNav() {
    const a = document.querySelector('[data-nav="diagram"]');
    if (a) a.href = `#/d/${prefs.lastRoot || TREES[0].id}`;
  }

  // ───────────── Diagram view (the visual tree) ─────────────
  const shortEn = (s) => s.replace(/^to /, '').replace(/ \/ to /g, ' / ');
  function wrapText(text, max, maxLines) {
    const lines = [];
    let cur = '';
    text.split(' ').forEach((w) => {
      if (cur && (cur + ' ' + w).length > max) { lines.push(cur); cur = w; } else cur = cur ? cur + ' ' + w : w;
    });
    if (cur) lines.push(cur);
    if (lines.length > maxLines) {
      lines.length = maxLines;
      lines[maxLines - 1] = lines[maxLines - 1].replace(/\s*\S*$/, '') + ' …';
    }
    return lines;
  }
  const arrowDefs = () => `<defs>${['sep', 'insep', 'both'].map((t) =>
    `<marker id="dah-${t}" class="t-${t}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" style="fill:var(--t)"/></marker>`).join('')}</defs>`;

  function dWord(b, x, y) {
    const stem = b.word.slice(b.prefix.length);
    return `<text class="d-word" x="${x}" y="${y}" data-speak="${esc(sayWord(b))}"><title>Listen: ${esc(sayWord(b))}</title>${b.refl ? '<tspan class="d-refl">sich </tspan>' : ''}<tspan class="pfx">${esc(b.prefix)}</tspan>${esc(stem)}</text>`;
  }
  function dLabel(b, i) {
    return `<text class="d-label" dy="-8"><textPath href="#dp${i}" startOffset="70%" text-anchor="middle"><tspan class="pfx">+ ${esc(b.prefix)}-</tspan> ${esc(b.cue || '')}</textPath></text>`;
  }
  // Meaning block, drawn at x=0 so it can be shifted after measuring the words.
  function dMeaning(t, b, y, maxChars, lineH, withSub) {
    const lines = wrapText(shortEn(b.en), maxChars, 2);
    const first = y - ((lines.length - 1) * lineH) / 2;
    const txt = lines.map((l, k) =>
      `<text class="d-mean-main" x="0" y="${first + k * lineH}">${k === 0 ? '“' : ''}${esc(l)}${k === lines.length - 1 ? '”' : ''}</text>`).join('');
    const sub = withSub ? `<text class="d-sub" x="0" y="${first + (lines.length - 1) * lineH + 24}">${b.level} · ${esc(b.perf)}</text>` : '';
    return `<a href="#/w/${t.id}?f=${encodeURIComponent(b.word)}" class="d-mean-link"><title>Details: ${esc(b.word)}</title><g class="d-mean meaning">${txt}${sub}</g></a>`;
  }
  function fitWidth(svg, minW, H) {
    const bb = svg.getBBox(); // content bounds in user units, child transforms included
    svg.setAttribute('viewBox', `0 0 ${Math.ceil(Math.max(minW, bb.x + bb.width + 24))} ${H}`);
  }

  // Largest font size (≤ max) at which `text` fits in `width` user units, measured with the real font.
  function fitFont(svg, text, max, width) {
    const probe = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    probe.setAttribute('class', 'd-root');
    probe.style.fontSize = max + 'px';
    probe.textContent = text;
    svg.appendChild(probe);
    const w = probe.getComputedTextLength();
    probe.remove();
    return w > width ? Math.floor((max * width) / w) : max;
  }

  // Centre each arrow label on the flat tail; slide it back if it's longer than the tail.
  function placeLabels(svg, tail) {
    svg.querySelectorAll('.d-link').forEach((p) => {
      const tp = svg.querySelector(`textPath[href="#${p.id}"]`);
      if (!tp) return;
      const L = p.getTotalLength();
      const len = tp.parentNode.getComputedTextLength();
      tp.setAttribute('startOffset', Math.round(Math.min(L - tail / 2 - 4, L - 14 - len / 2)));
    });
  }

  function drawWide(svg, t, kids) {
    const n = kids.length;
    const rowH = 104;
    const pad = 28;
    const H = pad * 2 + n * rowH;
    const cy = H / 2;
    const rootFont = fitFont(svg, t.verb, 88, 300);
    const rx = 170;
    const x1 = 340;
    const x2 = 640;
    const xm = x1 + (x2 - x1) * 0.38; // curve ends here; a flat tail carries the label
    let s = arrowDefs();
    s += `<g class="d-rootg">
      <text class="d-root" x="${rx}" y="${cy + rootFont * 0.28}" text-anchor="middle" style="font-size:${rootFont}px" data-speak="${esc(t.verb)}"><title>Listen: ${esc(t.verb)}</title>${esc(t.verb)}</text>
      <text class="d-root-en meaning" x="${rx}" y="${cy + rootFont * 0.28 + 46}" text-anchor="middle">“${esc(shortEn(t.en))}”</text>
      <text class="d-sub" x="${rx}" y="${cy + rootFont * 0.28 + 76}" text-anchor="middle">${esc(t.forms)}</text>
    </g>`;
    kids.forEach((b, i) => {
      const yc = pad + rowH * (i + 0.5);
      const ys = cy + (i - (n - 1) / 2) * 7;
      const dx = x2 - x1;
      s += `<g class="row t-${b.type}" data-i="${i}">
        <path id="dp${i}" class="d-link" d="M${x1},${ys} C${x1 + dx * 0.3},${ys} ${x1 + dx * 0.16},${yc} ${xm},${yc} L${x2},${yc}" marker-end="url(#dah-${b.type})"/>
        ${dLabel(b, i)}
        ${dWord(b, x2 + 20, yc + 15)}
        ${dMeaning(t, b, yc + 2, 26, 28, true)}
      </g>`;
    });
    svg.innerHTML = s;
    placeLabels(svg, x2 - xm);
    // Put the meaning column just right of the longest word.
    let maxRight = 0;
    svg.querySelectorAll('.d-word').forEach((w) => { const bb = w.getBBox(); maxRight = Math.max(maxRight, bb.x + bb.width); });
    const mx = Math.round(Math.max(maxRight + 44, 860));
    svg.querySelectorAll('.d-mean').forEach((g) => g.setAttribute('transform', `translate(${mx},0)`));
    fitWidth(svg, 1100, H);
  }

  function drawCompact(svg, t, kids) {
    const W = 520;
    const top = 200;
    const rowH = 150;
    const H = top + kids.length * rowH;
    const rootFont = fitFont(svg, t.verb, 72, 460);
    const tx = 30; // trunk x
    const cx = W / 2;
    let s = arrowDefs();
    s += `<g class="d-rootg">
      <text class="d-root" x="${cx}" y="${rootFont + 6}" text-anchor="middle" style="font-size:${rootFont}px" data-speak="${esc(t.verb)}"><title>Listen: ${esc(t.verb)}</title>${esc(t.verb)}</text>
      <text class="d-root-en meaning" x="${cx}" y="${rootFont + 50}" text-anchor="middle">“${esc(shortEn(t.en))}”</text>
      <text class="d-sub" x="${cx}" y="${rootFont + 80}" text-anchor="middle">${esc(t.forms)}</text>
    </g>
    <path class="d-trunk" d="M${cx},${rootFont + 96} C${cx},${top - 30} ${tx},${top - 60} ${tx},${top - 10} L${tx},${top + (kids.length - 1) * rowH + 8}"/>`;
    kids.forEach((b, i) => {
      const ry = top + i * rowH;
      s += `<g class="row t-${b.type}" data-i="${i}">
        <path id="dp${i}" class="d-link" d="M${tx},${ry - 6} C${tx},${ry + 40} ${tx + 8},${ry + 52} ${tx + 34},${ry + 52}" marker-end="url(#dah-${b.type})"/>
        <text class="d-label d-label-c" x="${tx + 44}" y="${ry + 10}"><tspan class="pfx">+ ${esc(b.prefix)}-</tspan> ${esc(b.cue || '')}</text>
        ${dWord(b, tx + 44, ry + 66)}
        <g transform="translate(${tx + 44},0)">${dMeaning(t, b, ry + 104, 34, 27, false)}</g>
      </g>`;
    });
    svg.innerHTML = s;
    fitWidth(svg, W, H);
  }

  function renderDiagram(id) {
    const t = TREES.find((x) => x.id === id);
    if (!t) return renderNotFound();
    rememberRoot(t, 'd');
    const kids = t.branches.filter(bonusOK);
    document.title = `${t.verb} — diagram — Wortbäume`;
    $app.innerHTML = `
      ${rootChrome(t, 'd')}
      <div class="tree-bar">
        ${LEGEND}
        <div class="actions">
          ${viewSwitch(t, 'd')}
          ${hideBtn()}
          <button type="button" class="btn small" id="print-btn" title="Print or save as PDF">Print</button>
          <a class="btn small primary" href="#/q/${t.id}" title="Quiz (Q)">${ICON.quiz} Quiz</a>
        </div>
      </div>
      <figure class="diagram-wrap hide-scope ${prefs.hide ? 'hide-meanings' : ''}" id="diagram-wrap">
        <svg class="diagram" id="diagram" role="img" aria-label="Word tree for ${esc(t.verb)}"></svg>
        <figcaption class="diagram-cap">Click a word to hear it · click a meaning for its details${prefs.hide ? ' · blurred meanings reveal on click' : ''}</figcaption>
      </figure>`;

    const wrapEl = document.getElementById('diagram-wrap');
    const svg = document.getElementById('diagram');
    document.getElementById('hide-toggle').addEventListener('click', (e) => toggleHide(e.currentTarget));
    document.getElementById('print-btn').addEventListener('click', () => window.print());

    let mode = null;
    const layout = (force) => {
      const m = wrapEl.clientWidth < 640 ? 'compact' : 'wide';
      if (m === mode && !force) return;
      mode = m;
      svg.classList.toggle('compact', m === 'compact');
      (m === 'wide' ? drawWide : drawCompact)(svg, t, kids);
    };
    const ro = new ResizeObserver(() => layout(false));
    ro.observe(wrapEl);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (svg.isConnected) layout(true); });
    cleanup = () => ro.disconnect();
    layout(true);

    svg.addEventListener('mouseover', (e) => {
      const row = e.target.closest('.row');
      svg.classList.toggle('has-active', !!row);
      svg.querySelectorAll('.row').forEach((r) => r.classList.toggle('active', r === row));
    });
    svg.addEventListener('mouseleave', () => {
      svg.classList.remove('has-active');
      svg.querySelectorAll('.row.active').forEach((r) => r.classList.remove('active'));
    });
  }

  // ───────────── Card view ─────────────
  function renderTree(id, focus) {
    const t = TREES.find((x) => x.id === id);
    if (!t) return renderNotFound();
    rememberRoot(t, 'w');
    const kids = t.branches.filter((b) => bonusOK(b) || b.word === focus);
    const k = knownCount(kids);
    document.title = `${t.verb} — Wortbäume`;

    $app.innerHTML = `
      ${rootChrome(t, 'w')}

      <div class="tree-bar">
        ${LEGEND}
        <div class="actions">
          ${viewSwitch(t, 'w')}
          ${hideBtn()}
          <button type="button" class="btn small" id="expand-all">Expand all</button>
          <a class="btn small primary" href="#/q/${t.id}" title="Quiz (Q)">${ICON.quiz} Quiz</a>
        </div>
      </div>

      <section class="tree hide-scope ${prefs.hide ? 'hide-meanings' : ''}" id="tree">
        <svg class="links" aria-hidden="true"></svg>
        <div class="root-card">
          <p class="eyebrow">Root verb</p>
          <h1 class="root-verb">${esc(t.verb)} ${speakBtn(t.verb)}</h1>
          <p class="root-en meaning">${esc(t.en)}</p>
          <div class="root-forms">${esc(t.forms)}</div>
          ${t.note ? `<p class="root-note">${esc(t.note)}</p>` : ''}
          <div class="root-progress"><div class="bar"><span style="width:${(k / kids.length) * 100}%"></span></div>${k}/${kids.length} known</div>
        </div>
        <ol class="branches">
          ${kids.map((b, idx) => branchHTML(b, idx)).join('')}
        </ol>
      </section>
    `;

    const tree = document.getElementById('tree');
    const svg = tree.querySelector('svg.links');

    document.getElementById('hide-toggle').addEventListener('click', (e) => toggleHide(e.currentTarget));
    document.getElementById('expand-all').addEventListener('click', (e) => {
      const all = [...tree.querySelectorAll('.branch')];
      const open = !all.every((li) => li.classList.contains('open'));
      all.forEach((li) => setOpen(li, open));
      e.currentTarget.textContent = open ? 'Collapse all' : 'Expand all';
    });

    tree.addEventListener('mouseover', (e) => {
      const li = e.target.closest('.branch');
      svg.classList.toggle('has-active', !!li);
      svg.querySelectorAll('g').forEach((g) => g.classList.toggle('active', !!li && g.dataset.i === li.dataset.i));
    });
    tree.addEventListener('mouseleave', () => {
      svg.classList.remove('has-active');
      svg.querySelectorAll('g.active').forEach((g) => g.classList.remove('active'));
    });

    let raf = 0;
    const redraw = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(drawLinks); };
    const ro = new ResizeObserver(redraw);
    ro.observe(tree);
    tree.querySelectorAll('.branch').forEach((li) => ro.observe(li));
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(redraw);
    cleanup = () => ro.disconnect();

    if (focus) {
      const li = tree.querySelector(`.branch[data-word="${CSS.escape(focus)}"]`);
      if (li) {
        setOpen(li, true);
        li.scrollIntoView({ block: 'start' });
        li.classList.add('flash');
      }
    }
    redraw();
  }

  function branchHTML(b, idx) {
    const st = status(b);
    return `
      <li class="branch t-${b.type} st-${st}" data-i="${idx}" data-word="${esc(b.word)}" data-key="${esc(b.key)}" id="b-${esc(b.word)}">
        <div class="b-head">
          <button type="button" class="b-toggle" aria-expanded="false" data-act="toggle">
            <span class="b-chip chip">+ ${esc(b.prefix)}-</span>
            <span class="b-word">${wordHTML(b)}</span>
            <span class="b-en meaning">${esc(b.en)}</span>
          </button>
          <div class="b-meta">
            ${b.extra ? '<span class="bonus" title="Bonus word beyond the starter list">bonus</span>' : ''}
            <span class="lvl lvl-${b.level}" title="Approx. CEFR level">${b.level}</span>
            <span class="status-dot" title="${st === 'known' ? 'Known' : st === 'learning' ? 'Learning' : 'New'}"></span>
            ${speakBtn(sayWord(b))}
            ${ICON.chev}
          </div>
        </div>
        <div class="b-body" hidden>
          <dl class="facts">
            ${b.more.length ? `<div><dt>Also</dt><dd class="meaning"><ul>${b.more.map((m) => `<li>${esc(m)}</li>`).join('')}</ul></dd></div>` : ''}
            <div><dt>Perfekt</dt><dd>${esc(b.perf)}</dd></div>
            <div><dt>Next review</dt><dd class="next-review">${dueLabel(b)}</dd></div>
            <div><dt>Stress</dt><dd class="stress">${stressHTML(b)}</dd></div>
            <div><dt>${TYPE_LABEL[b.type]}</dt><dd>${typeHint(b)}</dd></div>
          </dl>
          <p class="logic"><strong>Why:</strong> <span class="meaning">${esc(b.logic)}</span></p>
          ${b.note ? `<p class="note meaning">${esc(b.note)}</p>` : ''}
          <figure class="example">
            <p class="de" lang="de">${speakBtn(b.ex.de, 'Listen to the example')}<span>${exampleHTML(b.ex.de)}</span></p>
            <figcaption class="en meaning">${esc(b.ex.en)}</figcaption>
          </figure>
          <div class="b-actions">
            <button type="button" class="btn small known" data-act="known" aria-pressed="${st === 'known'}">✓ I know this</button>
            <button type="button" class="btn small" data-act="learning" aria-pressed="${st === 'learning'}">Still learning</button>
            <a class="link" href="#/p/${encodeURIComponent(b.prefix)}">All ${esc(b.prefix)}- verbs →</a>
          </div>
        </div>
      </li>`;
  }

  function setOpen(li, open) {
    li.classList.toggle('open', open);
    li.querySelector('.b-body').hidden = !open;
    li.querySelector('.b-toggle').setAttribute('aria-expanded', open);
  }

  function toggleHide(btn) {
    prefs.hide = !prefs.hide; savePrefs();
    document.querySelectorAll('.hide-scope').forEach((scope) => {
      scope.classList.toggle('hide-meanings', prefs.hide);
      scope.querySelectorAll('.meaning.revealed').forEach((m) => m.classList.remove('revealed'));
    });
    const b = btn || document.getElementById('hide-toggle');
    if (b) b.setAttribute('aria-pressed', prefs.hide);
  }

  function drawLinks() {
    const tree = document.getElementById('tree');
    if (!tree) return;
    const svg = tree.querySelector('svg.links');
    if (getComputedStyle(svg).display === 'none') return;
    const tr = tree.getBoundingClientRect();
    const rc = tree.querySelector('.root-card').getBoundingClientRect();
    const x1 = rc.right - tr.left;
    const y1 = rc.top + rc.height / 2 - tr.top;
    const markers = ['sep', 'insep', 'both'].map((t) =>
      `<marker id="ah-${t}" class="t-${t}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" style="fill:var(--t);stroke:none;opacity:1"/></marker>`).join('');
    let out = `<defs>${markers}</defs>`;
    const lis = tree.querySelectorAll('.branch');
    const spread = Math.min(8, (rc.height * 0.5) / Math.max(1, lis.length));
    lis.forEach((li, n) => {
      const lr = li.getBoundingClientRect();
      const hr = li.querySelector('.b-head').getBoundingClientRect();
      const x2 = lr.left - tr.left - 3;
      const y2 = hr.top + hr.height / 2 - tr.top;
      const ys = y1 + (n - (lis.length - 1) / 2) * spread; // fan the start points along the root card edge
      const dx = x2 - x1;
      const d = `M${x1 + 2},${ys} C${x1 + dx * 0.5},${ys} ${x2 - dx * 0.6},${y2} ${x2},${y2}`;
      const type = li.classList.contains('t-sep') ? 'sep' : li.classList.contains('t-insep') ? 'insep' : 'both';
      const prefix = li.querySelector('.pfx').textContent;
      const i = li.dataset.i;
      out += `<g class="t-${type}" data-i="${i}"><path id="lp${i}" d="${d}" marker-end="url(#ah-${type})"/><text dy="-6"><textPath href="#lp${i}" startOffset="80%" text-anchor="middle">+ ${esc(prefix)}-</textPath></text></g>`;
    });
    svg.innerHTML = out;
  }

  // ───────────── Prefix guide ─────────────
  function prefixWords(p) { return ALL.filter((b) => b.prefix === p); }

  function renderPrefixGuide() {
    document.title = 'Prefix guide — Wortbäume';
    const card = (p) => {
      const info = PREFIXES[p];
      const n = prefixWords(p).length;
      return `<a class="pfx-card t-${info.type}" href="#/p/${encodeURIComponent(p)}">
        <span class="pc-name">${esc(p)}-</span>
        <span class="pc-senses">${info.senses.map(esc).join(' · ')}</span>
        <span class="pc-count">${n} verb${n === 1 ? '' : 's'} in your trees</span>
      </a>`;
    };
    const group = (type, title) => {
      const ps = Object.keys(PREFIXES).filter((p) => PREFIXES[p].type === type)
        .sort((a, b) => prefixWords(b).length - prefixWords(a).length);
      return `<h2 class="group-title t-${type}"><span class="chip">${TYPE_LABEL[type]}</span> ${title}</h2><div class="pfx-grid">${ps.map(card).join('')}</div>`;
    };
    $app.innerHTML = `
      <p class="eyebrow">Prefix guide</p>
      <h1 class="h1">Learn the prefix, decode the verb.</h1>
      <p class="lede">Each prefix has a few core ideas. Most meanings in the trees are one of these ideas applied to the root verb, sometimes literally, often metaphorically.</p>

      <div class="explain">
        <div class="panel">
          <h3>Separable vs. inseparable</h3>
          <div class="table-wrap"><table class="compare">
            <thead><tr><th></th><th class="t-sep"><span class="chip">separable</span></th><th class="t-insep"><span class="chip">inseparable</span></th></tr></thead>
            <tbody>
              <tr><td>Stress</td><td class="de"><b>AUF</b>stehen</td><td class="de">ver<b>STEH</b>en</td></tr>
              <tr><td>Present</td><td class="de">Ich stehe um 7 <mark>auf</mark>.</td><td class="de">Ich verstehe das.</td></tr>
              <tr><td>Perfekt</td><td class="de">auf<mark>ge</mark>standen</td><td class="de">verstanden (no ge-)</td></tr>
              <tr><td>zu + Inf.</td><td class="de">auf<mark>zu</mark>stehen</td><td class="de"><mark>zu</mark> verstehen</td></tr>
              <tr><td>Subclause</td><td class="de">…, weil ich früh <mark>aufstehe</mark>.</td><td class="de">…, weil ich das verstehe.</td></tr>
            </tbody>
          </table></div>
        </div>
        <div class="panel t-both">
          <h3><span class="chip">either</span> über- · um- · unter- · (durch-, wider-)</h3>
          <p>These can go both ways. <strong>Stress decides</strong>: a stressed prefix separates and is usually literal; an unstressed one stays attached and is usually figurative.</p>
          <p class="ex-line">Er fährt das Schild <mark>um</mark>. <span style="color:var(--ink-3)">— knocks it over</span></p>
          <p class="ex-line">Er umfährt den Stau. <span style="color:var(--ink-3)">— drives around it</span></p>
        </div>
        <div class="panel">
          <h3>How to use the trees</h3>
          <ul>
            <li>Read the <strong>Why</strong> line for every branch: it's the mnemonic.</li>
            <li>Turn on <strong>Hide meanings</strong> and guess before you reveal.</li>
            <li>Open a prefix page to see the same idea across different roots (e.g. all <a href="#/p/ver">ver-</a> verbs).</li>
            <li>Quiz each tree until every dot is green.</li>
          </ul>
        </div>
      </div>

      ${group('sep', 'Separable prefixes')}
      ${group('insep', 'Inseparable prefixes')}
      ${group('both', 'Two-way prefixes')}
    `;
  }

  function renderPrefix(p) {
    const info = PREFIXES[p];
    if (!info) return renderNotFound();
    document.title = `${p}- — Wortbäume`;
    const words = prefixWords(p);
    const keys = Object.keys(PREFIXES);
    const i = keys.indexOf(p);
    const prev = keys[(i - 1 + keys.length) % keys.length];
    const next = keys[(i + 1) % keys.length];
    $app.innerHTML = `
      <nav class="crumbs" aria-label="Breadcrumb">
        <a href="#/prefixes">Prefix guide</a><span>/</span><span>${esc(p)}-</span>
        <span class="spacer"></span>
        <span class="pager">
          <a class="btn small" href="#/p/${encodeURIComponent(prev)}">← <span class="lbl">${esc(prev)}-</span></a>
          <a class="btn small" href="#/p/${encodeURIComponent(next)}"><span class="lbl">${esc(next)}-</span> →</a>
        </span>
      </nav>
      <section class="pfx-hero t-${info.type}">
        <div>
          <span class="chip">${TYPE_LABEL[info.type]}</span>
          <h1 class="pfx-big">${esc(p)}-</h1>
          <ul class="senses">${info.senses.map((s) => `<li>${esc(s)}</li>`).join('')}</ul>
        </div>
        ${words.length > 1 ? `<a class="btn primary" href="#/q/p-${encodeURIComponent(p)}">${ICON.quiz} Quiz ${esc(p)}- verbs</a>` : ''}
      </section>
      <p class="section-title">${words.length} verb${words.length === 1 ? '' : 's'} across your trees — same prefix, different roots:</p>
      <div class="word-list">
        ${words.map((b) => `
          <a class="word-card t-${b.type}" href="#/w/${b.root.id}?f=${encodeURIComponent(b.word)}">
            <span class="wc-word">${wordHTML(b)}</span>
            <span class="wc-en">${esc(b.en)}</span>
            <span class="wc-logic">${esc(b.logic)}</span>
            <span class="wc-root"><span class="lvl lvl-${b.level}">${b.level}</span> from <strong>${esc(b.root.verb)}</strong> (${esc(b.root.en)})</span>
          </a>`).join('') || '<p class="empty">No verbs with this prefix yet.</p>'}
      </div>
    `;
  }

  // ───────────── Quiz ─────────────
  const MODES = [['mix', 'Mixed'], ['de-en', 'German → English'], ['en-de', 'English → German'], ['cloze', 'Fill the gap']];
  const MODE_PROMPT = { 'de-en': 'What does it mean?', 'en-de': 'Which verb means…', cloze: 'Which verb fills the gap?' };

  function quizPool(scope) {
    if (scope === 'all') return { pool: ALL.filter(visible), title: 'Mixed quiz', back: '#/' };
    if (scope === 'learning') return { pool: ALL.filter((b) => status(b) === 'learning'), title: 'Review: still learning', back: '#/' };
    if (scope.startsWith('p-')) {
      const p = scope.slice(2);
      return { pool: prefixWords(p), title: `${p}- verbs`, back: `#/p/${encodeURIComponent(p)}` };
    }
    const t = TREES.find((x) => x.id === scope);
    if (t) return { pool: t.branches.filter(bonusOK), title: `${t.verb} tree`, back: `#/w/${t.id}` };
    return null;
  }

  function makeQuestion(b, mode) {
    const kind = mode === 'mix' ? shuffle(['de-en', 'en-de', 'cloze'])[0] : mode;
    // Prefer distractors from the same root (forces you to know the prefix), then fill from others.
    const same = shuffle(b.root.branches.filter((x) => x !== b));
    const other = shuffle(ALL.filter((x) => x.root !== b.root));
    const opts = [b];
    const seen = new Set([kind === 'de-en' ? norm(b.en) : b.word]);
    for (const x of [...same, ...other]) {
      if (opts.length >= 4) break;
      const id = kind === 'de-en' ? norm(x.en) : x.word;
      if (seen.has(id)) continue;
      seen.add(id); opts.push(x);
    }
    return { b, kind, options: shuffle(opts), answered: null };
  }

  function renderQuiz(scope) {
    const info = quizPool(scope);
    if (!info) return renderNotFound();
    document.title = `Quiz: ${info.title} — Wortbäume`;
    if (info.pool.length < 2) {
      $app.innerHTML = `<div class="quiz"><p class="eyebrow">Quiz</p><h1 class="h1">${esc(info.title)}</h1>
        <p class="lede">${scope === 'learning' ? 'Nothing marked as “still learning” yet. Answer a quiz question wrong or mark a word to add it here.' : 'Not enough words for a quiz with the current filters.'}</p>
        <p><a class="btn" href="${info.back}">← Back</a></p></div>`;
      return;
    }
    runSession({
      eyebrow: 'Practice quiz',
      title: info.title,
      back: info.back,
      items: shuffle(info.pool).slice(0, 10).map((b) => ({ type: 'q', b })),
      requeue: false,
      restart: () => renderQuiz(scope),
    });
  }

  // ───────────── Daily review (spaced repetition) ─────────────
  function renderReview() {
    document.title = 'Review — Wortbäume';
    const due = dueWords();
    const fresh = newWordsToday();
    if (!due.length && !fresh.length) {
      $app.innerHTML = `<div class="quiz">
        <p class="eyebrow">Daily review</p>
        <h1 class="h1">All done for today.</h1>
        <p class="lede">Nothing is due and you've met today's new words. Come back tomorrow, or practise freely with a quiz.</p>
        ${forecastHTML()}
        ${newPerDayHTML()}
        <p style="display:flex;gap:8px;flex-wrap:wrap"><a class="btn primary" href="#/q/all">Practice quiz</a><a class="btn" href="#/">← All verbs</a></p>
      </div>`;
      bindNewPerDay();
      return;
    }
    // Each new word gets an intro card; its question comes two intros later (I1 I2 I3 Q1 I4 Q2 …),
    // and due reviews are spread evenly through that sequence.
    const LAG = 2;
    const seq = [];
    fresh.forEach((b, i) => {
      seq.push({ type: 'intro', b });
      if (i >= LAG) seq.push({ type: 'q', b: fresh[i - LAG] });
    });
    fresh.slice(-LAG).forEach((b) => seq.push({ type: 'q', b }));
    const dueItems = shuffle(due).map((b) => ({ type: 'q', b }));
    const items = [];
    let j = 0;
    seq.forEach((it, k) => {
      items.push(it);
      while (j < dueItems.length && (j + 1) / (dueItems.length + 1) <= (k + 1) / seq.length) items.push(dueItems[j++]);
    });
    while (j < dueItems.length) items.push(dueItems[j++]);
    runSession({
      eyebrow: 'Daily review',
      title: `${due.length} due · ${fresh.length} new`,
      back: '#/',
      items,
      requeue: true,
      restart: renderReview,
      endExtra: () => forecastHTML(),
    });
  }

  function forecastHTML() {
    const t = today();
    const days = [1, 2, 3, 4, 5, 6, 7].map((d) => ({ d, n: ALL.filter((b) => progress[b.key] && progress[b.key].due === t + d).length }));
    const max = Math.max(1, ...days.map((x) => x.n));
    const names = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    const started = ALL.filter((b) => progress[b.key]).length;
    return `<div class="forecast">
      <p class="section-title">Coming up · ${started} of ${ALL.length} verbs in rotation · ${knownCount(ALL)} known</p>
      <div class="fc-bars">${days.map(({ d, n }) => {
        const label = d === 1 ? 'Tmrw' : names[new Date(Date.now() + d * 864e5).getDay()];
        return `<div class="fc-day" title="${n} due"><span class="fc-n">${n || ''}</span><span class="fc-bar" style="height:${(n / max) * 100}%"></span><span class="fc-l">${label}</span></div>`;
      }).join('')}</div>
    </div>`;
  }
  const newPerDayHTML = () => `<div class="npd"><span>New words per day</span>
    <div class="seg" role="group" aria-label="New words per day">${[0, 5, 10, 15, 20].map((n) => `<button type="button" data-npd="${n}" aria-pressed="${prefs.newPerDay === n}">${n}</button>`).join('')}</div></div>`;
  function bindNewPerDay(onChange) {
    $app.querySelectorAll('[data-npd]').forEach((btn) => btn.addEventListener('click', () => {
      prefs.newPerDay = +btn.dataset.npd; savePrefs();
      (onChange || renderReview)();
      updateBadge();
    }));
  }

  // ───────────── Session runner (shared by quiz + review) ─────────────
  function runSession(cfg) {
    const items = cfg.items.slice();
    const tries = new Map(); // word key → wrong answers this session
    const results = []; // { b, ok } for first attempts only
    const session = newSessionId(); // one practice session in the database (issue #17)
    let shownAt = 0;
    let idx = 0;
    let current = null;

    $app.innerHTML = `
      <div class="quiz">
        <div class="quiz-top">
          <div><p class="eyebrow">${esc(cfg.eyebrow)}</p><h1 class="h1" style="font-size:34px;margin:0">${esc(cfg.title)}</h1></div>
          <div class="seg" role="group" aria-label="Question type">
            ${MODES.map(([v, l]) => `<button type="button" data-mode="${v}" aria-pressed="${prefs.quizMode === v}">${l}</button>`).join('')}
          </div>
        </div>
        <div id="qbody"></div>
        <p style="margin-top:18px"><a href="${cfg.back}" class="link" style="color:var(--ink-2)">← Leave</a></p>
      </div>`;
    $app.querySelectorAll('[data-mode]').forEach((btn) => btn.addEventListener('click', () => {
      prefs.quizMode = btn.dataset.mode; savePrefs();
      $app.querySelectorAll('[data-mode]').forEach((x) => x.setAttribute('aria-pressed', x === btn));
      if (current && !current.intro && current.answered === null) show(); // re-ask in the new style
    }));
    const body = document.getElementById('qbody');

    const progressBar = () =>
      `<div class="quiz-progress"><div class="bar"><span style="width:${(idx / items.length) * 100}%"></span></div>${Math.min(idx + 1, items.length)} / ${items.length}</div>`;

    function optionHTML(q, x, n) {
      const label = q.kind === 'de-en' ? `<span>${esc(x.en)}</span>` : `<span class="de-opt t-${x.type}">${wordHTML(x)}</span>`;
      return `<button type="button" class="opt" data-n="${n}"><span class="k">${n + 1}</span>${label}</button>`;
    }

    const exampleBlock = (b) => `
      <figure class="example" style="margin:0">
        <p class="de" lang="de">${speakBtn(b.ex.de, 'Listen to the example')}<span>${exampleHTML(b.ex.de)}</span></p>
        <figcaption class="en">${esc(b.ex.en)}</figcaption>
      </figure>`;

    function showIntro(b) {
      introduce(b);
      current = { intro: true, answered: true };
      body.innerHTML = `${progressBar()}
        <div class="quiz-card intro-card t-${b.type}">
          <p class="q-kind"><span class="chip">New verb</span> from <strong>${esc(b.root.verb)}</strong> (${esc(b.root.en)}) <span class="lvl">${b.level}</span></p>
          <p class="q-prompt"><span>${wordHTML(b)}</span> ${speakBtn(sayWord(b))}</p>
          <p class="intro-en">${esc(b.en)}${b.more.length ? `<span> · ${b.more.map(esc).join(' · ')}</span>` : ''}</p>
          <p class="logic"><strong>+ ${esc(b.prefix)}- ${esc(b.cue || '')}:</strong> ${esc(b.logic)}</p>
          ${b.note ? `<p class="note">${esc(b.note)}</p>` : ''}
          ${exampleBlock(b)}
          <p class="q-hint" style="margin:12px 0 0">Perfekt: <strong>${esc(b.perf)}</strong> · Stress: <span class="stress">${stressHTML(b)}</span></p>
          <div class="q-next"><small>Enter ↵ · you'll be asked about it shortly</small><button type="button" class="btn primary" id="next">Got it →</button></div>
        </div>`;
      document.getElementById('next').addEventListener('click', next);
      document.getElementById('next').focus({ preventScroll: true });
    }

    function show() {
      const it = items[idx];
      const b = it.b;
      if (it.type === 'intro') { showIntro(b); return; }
      current = makeQuestion(b, prefs.quizMode);
      shownAt = performance.now();
      const q = current;
      let prompt;
      if (q.kind === 'de-en') prompt = `<p class="q-prompt t-${b.type}"><span>${wordHTML(b)}</span> ${speakBtn(sayWord(b))}</p><p class="q-hint">${MODE_PROMPT[q.kind]}</p>`;
      else if (q.kind === 'en-de') prompt = `<p class="q-prompt">${esc(b.en)}</p><p class="q-hint">${MODE_PROMPT[q.kind]} <span class="lvl">${b.level}</span></p>`;
      else prompt = `<p class="q-prompt sentence" lang="de">${exampleHTML(b.ex.de, true)}</p><p class="q-hint">“${esc(b.ex.en)}” — ${MODE_PROMPT.cloze}</p>`;
      const retry = tries.get(b.key) ? ' <span class="chip t-insep">again</span>' : '';
      body.innerHTML = `${progressBar()}
        <div class="quiz-card">
          <p class="q-kind">${MODES.find((m) => m[0] === q.kind)[1]}${retry}</p>
          ${prompt}
          <div class="options">${q.options.map((x, n) => optionHTML(q, x, n)).join('')}</div>
          <div id="fb"></div>
        </div>`;
      body.querySelectorAll('.opt').forEach((o) => o.addEventListener('click', () => answer(+o.dataset.n)));
    }

    function answer(n) {
      const q = current;
      if (!q || q.intro || q.answered !== null || !q.options[n]) return;
      q.answered = n;
      const b = q.b;
      const ok = q.options[n] === b;
      if (!results.some((r) => r.b === b)) results.push({ b, ok });
      const chosen = q.options[n];
      const p = recordAnswer(b, ok, {
        kind: q.kind,
        prompt: q.kind === 'de-en' ? b.word : q.kind === 'en-de' ? b.en : plain(b.ex.de),
        answer: q.kind === 'de-en' ? chosen.en : chosen.word,
        latency: Math.round(performance.now() - shownAt),
        session,
      });
      if (!ok) {
        tries.set(b.key, (tries.get(b.key) || 0) + 1);
        // Ask again later in this session (at most twice) so the right answer sticks.
        if (cfg.requeue && tries.get(b.key) <= 2) items.splice(Math.min(items.length, idx + 4), 0, { type: 'q', b });
      }
      body.querySelectorAll('.opt').forEach((o, k) => {
        o.disabled = true;
        if (q.options[k] === b) o.classList.add('correct');
        else if (k === n) o.classList.add('wrong');
        else o.classList.add('faded');
      });
      const when = ok
        ? `Next review: <strong>${dueLabel(b)}</strong>`
        : (cfg.requeue ? "You'll see it again in a moment." : 'It goes back into your daily review.');
      document.getElementById('fb').innerHTML = `
        <div class="feedback ${ok ? 'ok' : 'no'} t-${b.type}">
          <p class="verdict">${ok ? 'Richtig!' : 'Not quite.'} <span class="sched">${when}</span></p>
          <div><span class="fb-word">${wordHTML(b)}</span> — ${esc(b.en)} <span class="lvl">${esc(b.perf)}</span>${p.box ? ` <span class="box-pips" title="Box ${p.box} of ${INTERVALS.length - 1}">${boxPips(p.box)}</span>` : ''}</div>
          <p class="logic" style="margin-top:10px"><strong>Why:</strong> ${esc(b.logic)}</p>
          ${exampleBlock(b)}
        </div>
        <div class="q-next"><small>Enter ↵</small><button type="button" class="btn primary" id="next">${idx + 1 < items.length ? 'Next' : 'See results'} →</button></div>`;
      document.getElementById('next').addEventListener('click', next);
      document.getElementById('next').focus({ preventScroll: true });
      updateBadge();
    }

    function next() {
      idx++;
      if (idx < items.length) show(); else end();
    }

    function end() {
      current = null;
      const score = results.filter((r) => r.ok).length;
      const total = results.length;
      const missed = results.filter((r) => !r.ok).map((r) => r.b);
      const pct = total ? Math.round((score / total) * 100) : 100;
      body.innerHTML = `
        <div class="quiz-card" style="text-align:center">
          <p class="q-kind">Result · first tries</p>
          <p class="score-big">${score}/${total}</p>
          <p class="q-hint">${pct === 100 ? 'Perfekt! Every branch, mastered.' : pct >= 70 ? 'Stark! A few branches to revisit.' : 'Keep climbing. The missed ones come back soon.'}</p>
          ${missed.length ? `<ul class="missed" style="text-align:left">${missed.map((b) => `
            <li class="t-${b.type}"><a href="#/w/${b.root.id}?f=${encodeURIComponent(b.word)}"><span class="m-word">${wordHTML(b)}</span><span class="m-en">${esc(b.en)}</span></a></li>`).join('')}</ul>` : ''}
          ${cfg.endExtra ? `<div style="text-align:left">${cfg.endExtra()}</div>` : ''}
          <p style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
            <button type="button" class="btn primary" id="again">${cfg.requeue ? 'Check for more' : 'Go again'}</button>
            <a class="btn" href="${cfg.back}">Back</a>
          </p>
        </div>`;
      document.getElementById('again').addEventListener('click', cfg.restart);
    }

    const onKey = (e) => {
      if (e.target.matches('input, textarea') || e.ctrlKey || e.metaKey || e.altKey) return;
      if (!current) return;
      if (/^[1-4]$/.test(e.key) && !current.intro && current.answered === null) { e.preventDefault(); answer(+e.key - 1); }
      else if (e.key === 'Enter' && current.answered !== null && document.activeElement.id !== 'next') { e.preventDefault(); next(); }
    };
    document.addEventListener('keydown', onKey);
    cleanup = () => document.removeEventListener('keydown', onKey);
    show();
  }

  const boxPips = (box) => Array.from({ length: INTERVALS.length - 1 }, (_, i) => `<i class="${i < box ? 'on' : ''}"></i>`).join('');

  function renderNotFound() {
    $app.innerHTML = `<p class="eyebrow">404</p><h1 class="h1">That branch doesn't exist.</h1><p><a class="btn" href="#/">← All verbs</a></p>`;
  }

  // ───────────── Global events ─────────────
  document.addEventListener('click', (e) => {
    const sp = e.target.closest('[data-speak]');
    if (sp) { e.preventDefault(); e.stopPropagation(); speak(sp.dataset.speak); return; }

    // In hide mode, the first click on a blurred meaning reveals it instead of doing anything else.
    const m = e.target.closest('.hide-meanings .meaning:not(.revealed)');
    if (m) { e.preventDefault(); e.stopPropagation(); m.classList.add('revealed'); return; }

    const act = e.target.closest('[data-act]');
    if (!act) return;
    const li = act.closest('.branch');
    if (!li) return;
    const b = ALL.find((x) => x.key === li.dataset.key);
    if (act.dataset.act === 'toggle') setOpen(li, !li.classList.contains('open'));
    if (act.dataset.act === 'known' || act.dataset.act === 'learning') {
      const target = act.dataset.act;
      setStatus(b, status(b) === target ? 'new' : target);
      const st = status(b);
      li.classList.remove('st-new', 'st-known', 'st-learning');
      li.classList.add('st-' + st);
      li.querySelector('[data-act="known"]').setAttribute('aria-pressed', st === 'known');
      li.querySelector('[data-act="learning"]').setAttribute('aria-pressed', st === 'learning');
      const nr = li.querySelector('.next-review');
      if (nr) nr.textContent = dueLabel(b);
      updateBadge();
      const kids = b.root.branches.filter((x) => bonusOK(x) || document.querySelector(`.branch[data-key="${CSS.escape(x.key)}"]`));
      const k = knownCount(kids);
      const rp = document.querySelector('.root-progress');
      if (rp) rp.innerHTML = `<div class="bar"><span style="width:${(k / kids.length) * 100}%"></span></div>${k}/${kids.length} known`;
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const typing = e.target.matches('input, textarea, select');
    if (typing) return;
    const h = location.hash;
    if (e.key === '/' && document.getElementById('q')) { e.preventDefault(); document.getElementById('q').focus(); return; }
    if (h.startsWith('#/w/') || h.startsWith('#/d/')) {
      const view = h[2];
      const id = decodeURIComponent(h.slice(4).split('?')[0]);
      const i = TREES.findIndex((t) => t.id === id);
      if (i < 0) return;
      if (e.key === 'ArrowRight') location.hash = `#/${view}/${TREES[(i + 1) % TREES.length].id}`;
      else if (e.key === 'ArrowLeft') location.hash = `#/${view}/${TREES[(i - 1 + TREES.length) % TREES.length].id}`;
      else if (e.key === 'd' || e.key === 'D') location.hash = `#/${view === 'w' ? 'd' : 'w'}/${id}`;
      else if (e.key === 'h' || e.key === 'H') toggleHide();
      else if (e.key === 'q' || e.key === 'Q') location.hash = `#/q/${id}`;
      else if (e.key === 'Escape') location.hash = '#/';
    } else if (e.key === 'Escape' && (h.startsWith('#/p/') || h.startsWith('#/q/') || h === '#/prefixes')) {
      history.length > 1 ? history.back() : (location.hash = '#/');
    }
  });

  updateDiagramNav();
  if (!API) {
    route();
  } else {
    // Phone app: the brand mark leads back to today's session (no room for another
    // nav link on a phone), then progress is loaded from the database.
    const brand = document.querySelector('.brand');
    if (brand) {
      brand.href = '../';
      brand.setAttribute('aria-label', 'Back to today’s session');
      brand.title = 'Back to today';
      brand.classList.add('back-today');
      const arrow = document.createElement('i');   // not a span: the phone layout hides brand spans
      arrow.className = 'back-arrow'; arrow.setAttribute('aria-hidden', 'true'); arrow.textContent = '‹';
      brand.prepend(arrow);
    }
    const start = async () => {
      $app.innerHTML = '<p class="lede">Loading your progress…</p>';
      try {
        await loadServerProgress();
        route();
      } catch (e) {
        $app.innerHTML = `<div class="quiz"><p class="eyebrow">Word trees</p>
          <h1 class="h1">Can’t reach the practice server.</h1>
          <p class="lede">Your progress is in the practice database, so the trees need a connection. (${esc(e.message)})</p>
          <p><button type="button" class="btn primary" id="retry">Try again</button></p></div>`;
        document.getElementById('retry').addEventListener('click', start);
      }
    };
    start();
  }
})();
