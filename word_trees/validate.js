// Checks data.js for mistakes that would break the app or the diagrams.
// Run: node validate.js
const fs = require('fs');
const path = require('path');

const window = {};
new Function('window', fs.readFileSync(path.join(__dirname, 'data.js'), 'utf8'))(window);
const { WORD_TREES: trees, PREFIXES: prefixes } = window;

const LEVELS = ['A1', 'A2', 'B1', 'B2', 'C1'];
const TYPES = ['sep', 'insep', 'both'];
const MAX_CUE = 14; // longer cues bend around the diagram curve
const REQUIRED = ['word', 'prefix', 'cue', 'type', 'en', 'more', 'level', 'perf', 'logic', 'ex'];

const errors = [];
const warnings = [];
const ids = new Set();
const words = new Map();

trees.forEach((t) => {
  const where = t.id || '(tree without id)';
  ['id', 'verb', 'en', 'forms', 'branches'].forEach((f) => { if (!t[f]) errors.push(`${where}: missing ${f}`); });
  if (ids.has(t.id)) errors.push(`${where}: duplicate tree id`);
  ids.add(t.id);
  if (t.branches.length < 3) warnings.push(`${where}: only ${t.branches.length} branches`);
  if (t.branches.length > 9) warnings.push(`${where}: ${t.branches.length} branches (diagram gets tall)`);

  t.branches.forEach((b) => {
    const w = `${where}/${b.word}`;
    REQUIRED.forEach((f) => { if (b[f] === undefined) errors.push(`${w}: missing ${f}`); });
    if (!b.word || !b.prefix) return;
    if (!b.word.startsWith(b.prefix)) errors.push(`${w}: word does not start with prefix "${b.prefix}"`);
    if (!b.word.endsWith(t.verb)) warnings.push(`${w}: word does not end with root "${t.verb}"`);
    if (!prefixes[b.prefix]) errors.push(`${w}: prefix "${b.prefix}" missing from PREFIXES`);
    if (!TYPES.includes(b.type)) errors.push(`${w}: bad type "${b.type}"`);
    if (!LEVELS.includes(b.level)) errors.push(`${w}: bad level "${b.level}"`);
    if (!Array.isArray(b.more)) errors.push(`${w}: "more" must be an array`);
    if (b.cue && b.cue.length > MAX_CUE) errors.push(`${w}: cue "${b.cue}" is ${b.cue.length} chars (max ${MAX_CUE})`);
    if (b.ex) {
      if (!b.ex.de || !b.ex.en) errors.push(`${w}: example needs de + en`);
      else {
        const opens = (b.ex.de.match(/\{/g) || []).length;
        const closes = (b.ex.de.match(/\}/g) || []).length;
        if (!opens) errors.push(`${w}: example has no {braced} verb parts`);
        if (opens !== closes) errors.push(`${w}: unbalanced braces in example`);
      }
    }
    if (words.has(b.word)) errors.push(`${w}: duplicate word (also in ${words.get(b.word)})`);
    words.set(b.word, t.id);
  });
});

Object.entries(prefixes).forEach(([p, info]) => {
  if (!TYPES.includes(info.type)) errors.push(`PREFIXES.${p}: bad type`);
  if (![...words.keys()].some((w) => w.startsWith(p))) warnings.push(`PREFIXES.${p}: no verb uses it yet`);
});

const branchCount = trees.reduce((n, t) => n + t.branches.length, 0);
console.log(`${trees.length} trees, ${branchCount} branches, ${Object.keys(prefixes).length} prefixes`);
warnings.forEach((m) => console.log('warn  ' + m));
errors.forEach((m) => console.log('ERROR ' + m));
if (errors.length) { console.log(`\n${errors.length} error(s)`); process.exit(1); }
console.log('OK');
