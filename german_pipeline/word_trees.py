"""
german_pipeline.word_trees
~~~~~~~~~~~~~~~~~~~~~~~~~~
Read the curated Wortbäume data (``word_trees/data.js``) from Python and look
up root verbs, prefixes and prefixed verbs (issue #43, used by the AI Agent's
``lookup_word_tree`` tool), and import the prefixed verbs into ``vocab_items``
as practice items (issue #30, ``python cli.py import-word-trees``).

``data.js`` is plain JavaScript (``window.WORD_TREES = [...]`` and
``window.PREFIXES = {...}``), so it is evaluated by Node.js and returned as
JSON; that way the JS is parsed exactly as the browser app sees it.  Results
are cached per file modification time.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
WORD_TREES_DIR = ROOT / "word_trees"
DATA_JS = WORD_TREES_DIR / "data.js"

TYPE_LABEL = {"sep": "separable", "insep": "inseparable", "both": "separable or inseparable"}

_EXTRACT_JS = r"""
const fs = require('fs');
const window = {};
new Function('window', fs.readFileSync(process.argv[1], 'utf8'))(window);
process.stdout.write(JSON.stringify({trees: window.WORD_TREES || [], prefixes: window.PREFIXES || {}}));
"""


def load_data(data_js: Path = DATA_JS) -> dict:
    """``{"trees": [...], "prefixes": {...}}`` from data.js (cached by mtime)."""
    data_js = Path(data_js)
    return _load_cached(str(data_js.resolve()), data_js.stat().st_mtime_ns)


@lru_cache(maxsize=4)
def _load_cached(path: str, _mtime_ns: int) -> dict:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("node is required to read word_trees/data.js (install Node.js).")
    out = subprocess.run([node, "-e", _EXTRACT_JS, path], capture_output=True,
                         text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------

def _fold(s: str) -> str:
    """Lower-case, drop 'sich ' and hyphens, and fold umlauts (über = ueber = uber)."""
    s = (s or "").strip().lower()
    if s.startswith("sich "):
        s = s[5:]
    s = s.strip("-– ").replace("ß", "ss")
    # Matching key only (both sides are folded the same way): ä/ae → a etc.
    s = "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))
    for a, b in (("ae", "a"), ("oe", "o"), ("ue", "u")):
        s = s.replace(a, b)
    return s


def _plain_example(ex: Optional[dict]) -> Optional[dict]:
    if not ex:
        return None
    return {"de": ex.get("de", "").replace("{", "").replace("}", ""), "en": ex.get("en", "")}


def _branch(b: dict, root: dict, full: bool = True, logic: bool = False) -> dict:
    out = {
        "word": ("sich " if b.get("refl") else "") + b["word"],
        "root": root["verb"],
        "prefix": b.get("prefix"),
        "type": TYPE_LABEL.get(b.get("type"), b.get("type")),
        "cue": b.get("cue"),
        "en": b.get("en"),
        "level": b.get("level"),
    }
    if logic and not full:
        out["logic"] = b.get("logic")
    if full:
        out.update({
            "more": b.get("more") or [],
            "perfekt": b.get("perf"),
            "logic": b.get("logic"),
            "note": b.get("note"),
            "example": _plain_example(b.get("ex")),
        })
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def _prefix_info(name: str, p: dict) -> dict:
    return {"prefix": name, "type": TYPE_LABEL.get(p.get("type"), p.get("type")),
            "senses": p.get("senses") or [], "tip": p.get("tip")}


def lookup(query: str, kind: str = "auto", data: Optional[dict] = None) -> dict:
    """Look *query* up in the word-trees data.

    *kind*: ``"root"`` (a root verb's whole tree, e.g. ``stellen``),
    ``"prefix"`` (what a prefix does plus every verb that uses it, e.g.
    ``ent`` / ``ent-``), ``"word"`` (one prefixed verb, e.g. ``verstehen``)
    or ``"auto"`` (try root, then prefix, then word).

    Returns ``{"found": True, "kind": ..., ...}`` or ``{"found": False, ...}``
    with the available roots and prefixes, so the caller can say what the
    curated data does and doesn't cover.
    """
    data = data if data is not None else load_data()
    trees, prefixes = data["trees"], data["prefixes"]
    q = _fold(query)
    kinds = ("root", "prefix", "word") if kind == "auto" else (kind,)

    for k in kinds:
        if k == "root":
            for t in trees:
                if q in (_fold(t["verb"]), _fold(t.get("id", ""))):
                    return {
                        "found": True, "kind": "root", "verb": t["verb"], "en": t.get("en"),
                        "forms": t.get("forms"), "note": t.get("note"),
                        "branches": [_branch(b, t, full=False) for b in t["branches"]],
                    }
        elif k == "prefix":
            for name, p in prefixes.items():
                if q == _fold(name):
                    verbs = [_branch(b, t, full=False, logic=True)
                             for t in trees for b in t["branches"]
                             if _fold(b.get("prefix", "")) == q]
                    return {"found": True, "kind": "prefix", **_prefix_info(name, p),
                            "verbs": verbs}
        elif k == "word":
            for t in trees:
                for b in t["branches"]:
                    if q == _fold(b["word"]):
                        p = prefixes.get(b.get("prefix"))
                        return {
                            "found": True, "kind": "word", **_branch(b, t),
                            "prefix_info": _prefix_info(b["prefix"], p) if p else None,
                            "same_root": [x["word"] for x in t["branches"] if x is not b],
                        }
        else:
            raise ValueError(f"unknown kind {kind!r}")

    return {
        "found": False, "query": query,
        "message": "Not in the curated word trees.",
        "roots": [t["verb"] for t in trees],
        "prefixes": sorted(prefixes),
    }


# ---------------------------------------------------------------------------
# Import into vocab_items (issue #30)
# ---------------------------------------------------------------------------
#
# Every branch verb becomes one ``vocab_items`` row under the ``word_trees``
# source (matched on ``lemma`` = the infinitive, so re-running updates rows in
# place) plus one ``examples`` row with the curated sentence.  The braces in
# ``ex.de`` mark the verb parts; they become the gap-fill target, with the two
# parts of a separated verb joined by ``drills.CLOZE_PART_SEP``
# ("stehe … auf").  Removing a verb from data.js does not delete it from the
# DB: its practice history is kept.

SOURCE = "word_trees"
EXAMPLE_STYLE = "word_trees"

_TYPE_DE = {"sep": "trennbar", "insep": "untrennbar", "both": "trennbar oder untrennbar"}
_LEVEL_DIFFICULTY = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 5}

_VOCAB_FIELDS = ("de", "de_mit_artikel", "en", "notes", "word_type")
_EXAMPLE_FIELDS = ("de", "en", "cloze", "difficulty")


def split_braces(marked: str) -> tuple[str, Optional[str]]:
    """``"Ich {stehe} früh {auf}."`` → ``("Ich stehe früh auf.", "stehe … auf")``.

    Returns the plain sentence and the cloze target (``None`` without braces).
    """
    from german_pipeline.drills import CLOZE_PART_SEP

    parts = [p.strip() for p in re.findall(r"\{([^{}]*)\}", marked or "") if p.strip()]
    plain = (marked or "").replace("{", "").replace("}", "").strip()
    return plain, (CLOZE_PART_SEP.join(parts) if parts else None)


def _notes(b: dict) -> str:
    """e.g. ``"Verb, trennbar (auf-) · Perfekt: ist aufgestanden · A1"``."""
    head = "Reflexives Verb" if b.get("refl") else "Verb"
    if b.get("type") in _TYPE_DE:
        head += f", {_TYPE_DE[b['type']]}"
    if b.get("prefix"):
        head += f" ({b['prefix']}-)"
    bits = [head]
    if b.get("perf"):
        bits.append(f"Perfekt: {b['perf']}")
    if b.get("level"):
        bits.append(b["level"])
    return " · ".join(bits)


def vocab_rows(data: Optional[dict] = None) -> list[dict]:
    """One practice row per branch verb (see the block comment above)."""
    data = data if data is not None else load_data()
    rows = []
    for t in data["trees"]:
        for b in t["branches"]:
            word = ("sich " if b.get("refl") else "") + b["word"]
            ex = None
            if b.get("ex") and b["ex"].get("de"):
                de, cloze = split_braces(b["ex"]["de"])
                ex = {"de": de, "en": b["ex"].get("en") or "", "cloze": cloze,
                      "difficulty": _LEVEL_DIFFICULTY.get(b.get("level"), 3)}
            rows.append({
                "lemma": b["word"], "de": word, "de_mit_artikel": word,
                "en": b.get("en") or "", "notes": _notes(b), "word_type": "verb",
                "example": ex,
            })
    return rows


@dataclass
class ImportReport:
    inserted: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    #: Under ``word_trees`` in the DB but no longer in data.js (kept as is).
    missing: list[str] = field(default_factory=list)
    #: ``(word, source)`` for verbs that are also in the DB under another source.
    elsewhere: list[tuple[str, str]] = field(default_factory=list)


def import_vocab(con: sqlite3.Connection, rows: list[dict], *, dry_run: bool = False) -> ImportReport:
    """Insert or update *rows* (from :func:`vocab_rows`) under ``word_trees``.

    Idempotent: rows whose vocab fields and example are unchanged are left
    alone, and an existing row's ``id`` (so its attempts and review schedule)
    is kept when it changes.  With *dry_run* nothing is written, so a
    read-only connection works.  Otherwise all changes are committed together.
    New rows get ``enriched_at`` so the LLM backfill (#39) skips them.
    """
    has_cloze = "cloze" in {r[1] for r in con.execute("PRAGMA table_info(examples)")}
    existing: dict[str, dict] = {}
    for id_, lemma, *vals in con.execute(
            f"SELECT id, lemma, {', '.join(_VOCAB_FIELDS)} FROM vocab_items WHERE source = ?",
            (SOURCE,)):
        existing[lemma] = {"id": id_, **dict(zip(_VOCAB_FIELDS, vals)), "example": None}
    by_id = {e["id"]: e for e in existing.values()}
    for vocab_id, de, en, cloze, diff in con.execute(
            "SELECT e.vocab_id, e.de_sentence, e.en_sentence, "
            + ("e.cloze" if has_cloze else "NULL") + ", e.difficulty "
            "FROM examples e JOIN vocab_items v ON v.id = e.vocab_id "
            "WHERE v.source = ? AND e.style_tag = ? ORDER BY e.id", (SOURCE, EXAMPLE_STYLE)):
        if vocab_id in by_id and by_id[vocab_id]["example"] is None:
            by_id[vocab_id]["example"] = {"de": de, "en": en or "", "cloze": cloze,
                                          "difficulty": diff}

    report = ImportReport()
    words = {r["de"].lower() for r in rows}
    report.elsewhere = sorted(
        (de, src or "") for de, src in con.execute(
            "SELECT de, source FROM vocab_items WHERE source IS NULL OR source <> ?", (SOURCE,))
        if (de or "").strip().lower() in words)
    report.missing = sorted(set(existing) - {r["lemma"] for r in rows})

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    try:
        for r in rows:
            old = existing.get(r["lemma"])
            if old is None:
                report.inserted.append(r["de"])
                if not dry_run:
                    cur = con.execute(
                        "INSERT INTO vocab_items (de, de_mit_artikel, en, af, notes, word_type, "
                        "lemma, created_at, source, enriched_at) "
                        "VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?)",
                        (r["de"], r["de_mit_artikel"], r["en"], r["notes"], r["word_type"],
                         r["lemma"], now, SOURCE, now))
                    _write_example(con, cur.lastrowid, r["example"])
                continue
            same_vocab = all(old[f] == r[f] for f in _VOCAB_FIELDS)
            same_ex = _same_example(old["example"], r["example"])
            if same_vocab and same_ex:
                report.unchanged += 1
                continue
            report.updated.append(r["de"])
            if dry_run:
                continue
            if not same_vocab:
                con.execute(
                    f"UPDATE vocab_items SET {', '.join(f + ' = ?' for f in _VOCAB_FIELDS)} "
                    "WHERE id = ?",
                    [r[f] for f in _VOCAB_FIELDS] + [old["id"]])
            if not same_ex:
                con.execute("DELETE FROM examples WHERE vocab_id = ? AND style_tag = ?",
                            (old["id"], EXAMPLE_STYLE))
                _write_example(con, old["id"], r["example"])
        if not dry_run:
            con.commit()
    except Exception:
        if not dry_run:
            con.rollback()
        raise
    return report


def _same_example(old: Optional[dict], new: Optional[dict]) -> bool:
    if old is None or new is None:
        return old is new
    return all(old[f] == new[f] for f in _EXAMPLE_FIELDS)


def _write_example(con: sqlite3.Connection, vocab_id: int, ex: Optional[dict]) -> None:
    if not ex:
        return
    from german_pipeline import storage
    storage.insert_example(con, vocab_id=vocab_id, de_sentence=ex["de"], en_sentence=ex["en"],
                           difficulty=ex["difficulty"], style_tag=EXAMPLE_STYLE,
                           cloze=ex["cloze"])
