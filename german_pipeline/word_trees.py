"""
german_pipeline.word_trees
~~~~~~~~~~~~~~~~~~~~~~~~~~
Read the curated Wortbäume data (``word_trees/data.js``) from Python and look
up root verbs, prefixes and prefixed verbs (issue #43, used by the AI Agent's
``lookup_word_tree`` tool).

``data.js`` is plain JavaScript (``window.WORD_TREES = [...]`` and
``window.PREFIXES = {...}``), so it is evaluated by Node.js and returned as
JSON; that way the JS is parsed exactly as the browser app sees it.  Results
are cached per file modification time.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unicodedata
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
