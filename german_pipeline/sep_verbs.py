"""
german_pipeline.sep_verbs
~~~~~~~~~~~~~~~~~~~~~~~~~
Typed drill for separable and inseparable verbs (issue #38): drill type
``"sep_verb"``.

The learner sees an example sentence with **two gaps** — one where the
conjugated verb stands (position 2, or 1 in a question or command) and one
at the end of the clause — plus the English meaning of the verb and of the
sentence, and types the verb in one field (every UI also shows
:data:`INSTRUCTION`)::

    Am Wochenende ____ ich erst um zehn Uhr ____.
      (to get up — At the weekend I don't get up until ten.)
    > stehe auf

One field rather than two because it is quicker on a phone (no switching
fields with the keyboard open), the order of the parts doesn't matter, and
an inseparable verb is simply one word.

Separable and inseparable verbs get the same two gaps, so the prompt never
gives away whether the verb splits: for ``Ich ____ keine Milch ____.``
(vertragen) the answer is ``vertrage`` and the last gap stays empty.

Which sentences are used (all derived, nothing is written to the DB)
--------------------------------------------------------------------
An item qualifies through one of its example sentences (``item["examples"]``,
each ``{"de", "en", "cloze"}``):

* **Split separable verb** — the cloze target has two parts joined by
  :data:`drills.CLOZE_PART_SEP` (``"stehe … auf"``; word-tree verbs, #30)
  and the second part is a separable prefix.
* **Split separable verb, derived** — the target is one word (``"hält"``),
  the verb's infinitive starts with a separable prefix (``anhalten``) and that
  prefix stands on its own at the end of the same clause (``… bis Freitag
  an.``).
* **Inseparable verb in verb position** — the target is one word that starts
  with an inseparable prefix (be-, ver-, er-, … or a two-way prefix like
  über- used inseparably) and is *not* at the end of its clause, i.e. it is
  the conjugated verb in position 1 or 2 (``Verstehst du …?``, ``Sie erhalten
  …``).  Infinitives and participles at the end of a clause are left to the
  ordinary cloze drill.

Grading (:func:`grade_answer`)
------------------------------
Only the gold answer is needed (``"stehe … auf"`` or ``"verstehe"``), so the
API can stay stateless.  The two parts may be typed in either order and with
any separator (``stehe auf``, ``auf stehe``, ``stehe … auf``, ``stehe, auf``).
Small typos and ae/oe/ue/ss are accepted on the verb as in :mod:`grade`; the
prefix must be exact.  Error tags:

``word_order``      a separable verb typed in one piece (``aufstehe``), or an
                    inseparable verb split up (``stehe ver``)
``prefix``          a different prefix (``stehe an`` for ``stehe … auf``)
``prefix_missing``  the verb without its prefix (``stehe``)
``verb_form``       the prefix is right but the verb form is not (``stehst auf``)

:func:`feedback_note` explains the position rule for each of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

DRILL_TYPE = "sep_verb"

#: Prefixes that split off in a main clause (aufstehen → ich stehe … auf).
SEPARABLE: frozenset[str] = frozenset("""
    ab an auf aus bei dar ein empor entgegen fern fest fort frei gegenüber her herab
    heran herauf heraus herbei herein herum herunter hervor heim hin hinab hinauf
    hinaus hinein hinunter hinzu hoch los mit nach nieder statt teil vor voran voraus
    vorbei weg weiter zu zurecht zurück zusammen zwischen
""".split())
#: Prefixes that never split off (verstehen → ich verstehe).
INSEPARABLE: frozenset[str] = frozenset("be emp ent er ge miss ver zer".split())
#: Prefixes that can go either way, depending on the verb (übersetzen).
TWO_WAY: frozenset[str] = frozenset("durch hinter über um unter voll wider wieder".split())
ALL_PREFIXES: frozenset[str] = SEPARABLE | INSEPARABLE | TWO_WAY

#: A prefix only counts when this much of the infinitive is left after it
#: (``stehen``), so ``geben``/``gehen``/``bellen`` are not read as prefixed.
_MIN_STEM = 5
#: The same for conjugated forms when grading (``ver|geht``).
_MIN_FORM_STEM = 3

_GAP = "____"

#: Shown with every drill of this type (CLI, Practice page, phone app).
INSTRUCTION = ("Type the verb. If it splits, its prefix goes in the last gap; "
               "if not, leave that gap empty.")

#: Punctuation that ends a clause when followed by a space or the end
#: (not the dot of an ordinal: "vom 3. März").
_CLAUSE_END = re.compile(r"(?<!\d)[,.;:!?](?=\s|$)|[.!?]$|$")
_CLAUSE_START = re.compile(r"[,;:](?=\s)")
#: Finite auxiliaries/modals: a prefixed word after one of these in the same
#: clause is an infinitive or participle ("muss ersetzt werden"), not the verb.
_AUX = frozenset("""
    bin bist ist sind seid war warst waren wart habe hast hat haben habt hatte hattest
    hatten hattet werde wirst wird werden werdet wurde wurden kann kannst können könnt
    konnte konnten muss musst müssen müsst musste mussten will willst wollen wollt
    wollte wollten soll sollst sollen sollt sollte sollten darf darfst dürfen dürft
    durfte durften mag magst mögen möchte möchtest möchten lasse lässt lassen
""".split())
_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
_NOTES_PREFIX = re.compile(r"\b(trennbar oder untrennbar|untrennbar|trennbar)\s*\((\w+)-\)",
                           re.IGNORECASE)
_SEPARATORS = re.compile(r"\s*(?:…|\.\.\.+|[,;/|+])\s*")


@dataclass(frozen=True)
class Frame:
    """One sentence turned into a separable-verb drill."""

    sentence: str            # the full example sentence
    en_sentence: str         # its translation ('' when unknown)
    finite: str              # conjugated verb as in the sentence ("stehe", "Verstehst")
    prefix: Optional[str]    # split-off prefix ("auf"); None when the verb stays whole
    prompt: str              # sentence with two gaps + hint line

    @property
    def separable(self) -> bool:
        return self.prefix is not None

    @property
    def gold(self) -> str:
        """``"stehe … auf"`` or ``"verstehe"`` (also what the UIs show)."""
        from german_pipeline.drills import CLOZE_PART_SEP
        return f"{self.finite}{CLOZE_PART_SEP}{self.prefix}" if self.prefix else self.finite


# ---------------------------------------------------------------------------
# Finding a usable sentence
# ---------------------------------------------------------------------------

def _infinitive(item: dict) -> str:
    """``"Aufspüren = etwas finden"`` → ``"aufspüren"``; ``"sich verhalten"`` → ``"verhalten"``."""
    de = (item.get("de") or "").strip()
    de = re.split(r"\s*(?:=|/|\s-\s|\(|,)", de, maxsplit=1)[0].strip().lower()
    if de.startswith("sich "):
        de = de[5:].strip()
    return de


def split_prefix(word: str, prefixes: frozenset[str] = ALL_PREFIXES,
                 min_stem: int = _MIN_STEM) -> Optional[str]:
    """Longest prefix in *prefixes* that *word* starts with, leaving at least
    *min_stem* letters (``"aufstehen"`` → ``"auf"``), else ``None``.

    Infinitives use ``_MIN_STEM``; conjugated forms in answers are shorter
    (``vergeht``), so grading uses ``_MIN_FORM_STEM``."""
    w = word.lower()
    best = None
    for p in prefixes:
        if w.startswith(p) and len(w) - len(p) >= min_stem and (best is None or len(p) > len(best)):
            best = p
    return best


def verb_prefix(item: dict) -> tuple[Optional[str], Optional[str]]:
    """``(prefix, kind)`` of the item's verb; kind is ``"sep"``, ``"insep"`` or ``"both"``.

    Word-tree items say it in their notes (``"Verb, trennbar (auf-)"``); for
    other verbs the infinitive is matched against the prefix lists.
    ``(None, None)`` when the item is not a prefixed verb.
    """
    notes = item.get("notes") or ""
    m = _NOTES_PREFIX.search(notes)
    if m:
        label, prefix = m.group(1).lower(), m.group(2).lower()
        kind = {"trennbar": "sep", "untrennbar": "insep"}.get(label, "both")
        return prefix, kind
    if not re.search(r"verb", notes, re.IGNORECASE):
        return None, None
    inf = _infinitive(item)
    if " " in inf or not re.search(r"(?:en|ern|eln)$", inf):
        return None, None
    prefix = split_prefix(inf)
    if prefix is None:
        return None, None
    kind = "sep" if prefix in SEPARABLE else "insep" if prefix in INSEPARABLE else "both"
    return prefix, kind


def _find_word(sentence: str, word: str, start: int = 0) -> Optional[re.Match]:
    return re.compile(rf"(?<!\w){re.escape(word)}(?!\w)", re.IGNORECASE).search(sentence, start)


def _clause_end(sentence: str, pos: int) -> int:
    """Index of the punctuation (or end) closing the clause that runs on from *pos*."""
    return _CLAUSE_END.search(sentence, pos).start()


def _last_word_before(sentence: str, end: int, start: int) -> Optional[re.Match]:
    last = None
    for m in _WORD.finditer(sentence, start, end):
        last = m
    return last


def _make_prompt(sentence: str, spans: list[tuple[int, int]], insert_at: Optional[int],
                 en: str) -> Optional[str]:
    """Blank *spans* (and add an empty gap at *insert_at*) in *sentence*."""
    cuts = sorted([(s, e) for s, e in spans] + ([(insert_at, insert_at)] if insert_at is not None else []))
    out, last = "", 0
    for s, e in cuts:
        before = sentence[last:s]
        if s == e and before and not before.endswith(" "):
            before += " "                       # "… keine Milch ____."
        out += before + _GAP
        last = e
    out += sentence[last:]
    if not out.replace(_GAP, "").strip(" .,!?;:"):
        return None
    return f"{out}\n  ({en})" if en else out


def _frame_from_example(item: dict, ex: dict, prefix: Optional[str],
                        kind: Optional[str]) -> Optional[Frame]:
    from german_pipeline.drills import CLOZE_PART_SEP

    sentence = (ex.get("de") or "").strip()
    target = (ex.get("cloze") or "").strip()
    en_sentence = (ex.get("en") or "").strip()
    # Hint: the verb's meaning and the sentence's ("to get up — At the weekend …").
    en = " — ".join(x for x in ((item.get("en") or "").strip(), en_sentence) if x)
    if not sentence or not target:
        return None

    sep = CLOZE_PART_SEP.strip()
    if sep in target:
        parts = [p.strip() for p in target.split(sep) if p.strip()]
        if len(parts) != 2 or " " in parts[0] or " " in parts[1]:
            return None
        finite, pre = parts
        if pre.lower() not in SEPARABLE | TWO_WAY:
            return None
        if prefix and pre.lower() != prefix:
            return None
        m1 = _find_word(sentence, finite)
        m2 = _find_word(sentence, pre, m1.end()) if m1 else None
        if not m1 or not m2:
            return None
        prompt = _make_prompt(sentence, [m1.span(), m2.span()], None, en)
        if prompt is None:
            return None
        return Frame(sentence, en_sentence, m1.group(0), m2.group(0).lower(), prompt)

    if " " in target or prefix is None:
        return None
    m = _find_word(sentence, target)
    if m is None:
        return None
    word = m.group(0)
    end = _clause_end(sentence, m.end())

    # Separable verb, split in the sentence: "Das Wetter hält … an."
    if kind in ("sep", "both") and not word.lower().startswith(prefix):
        last = _last_word_before(sentence, end, m.end())
        if last is None or last.group(0).lower() != prefix:
            return None
        prompt = _make_prompt(sentence, [m.span(), last.span()], None, en)
        if prompt is None:
            return None
        return Frame(sentence, en_sentence, word, prefix, prompt)

    # Inseparable verb as the conjugated verb (not at the end of its clause).
    if kind in ("insep", "both") and word.lower().startswith(prefix):
        if _last_word_before(sentence, end, m.end()) is None:
            return None                         # clause-final: infinitive/participle
        starts = [c.end() for c in _CLAUSE_START.finditer(sentence, 0, m.start())]
        earlier = [w.group(0).lower() for w in _WORD.finditer(sentence, starts[-1] if starts else 0,
                                                              m.start())]
        if earlier and earlier[-1] == "zu" or _AUX.intersection(earlier):
            return None                         # "zu verstehen", "muss ersetzt werden"
        prompt = _make_prompt(sentence, [m.span()], end, en)
        if prompt is None:
            return None
        return Frame(sentence, en_sentence, word, None, prompt)
    return None


def frame(item: dict) -> Optional[Frame]:
    """The first example sentence of *item* that makes a separable-verb drill,
    or ``None``.  Deterministic: consumes no randomness."""
    prefix, kind = verb_prefix(item)
    for ex in item.get("examples") or []:
        made = _frame_from_example(item, ex, prefix, kind)
        if made is not None:
            return made
    return None


def make_drill(item: dict) -> Optional[tuple[str, str]]:
    """``(prompt, gold_answer)`` for *item*, or ``None`` when it does not qualify."""
    f = frame(item)
    return (f.prompt, f.gold) if f else None


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def _tokens(answer: str) -> list[str]:
    """Words of a typed answer; ``…``, ``...``, commas, slashes and a
    trailing hyphen (``auf-``) are separators, not part of the answer."""
    s = _SEPARATORS.sub(" ", (answer or "").strip())
    return [t.strip("-–").lower() for t in s.split() if t.strip("-–")]


def _fold(s: str) -> str:
    from german_pipeline.grade import _translit
    return _translit(s.lower())


def _match(gold_word: str, user_word: str) -> tuple[bool, str]:
    """Verb word compared like a typed cloze answer (typos, ae/oe/ue/ss)."""
    from german_pipeline import grade
    ok, tags, _ = grade.grade("cloze", gold_word, user_word)
    return ok, tags


def _same(a: str, b: str) -> bool:
    return _fold(a) == _fold(b)


def _is_prefix(word: str) -> bool:
    return _fold(word) in _FOLDED_PREFIXES


_FOLDED_PREFIXES = frozenset(p.replace("ü", "ue").replace("ö", "oe").replace("ä", "ae")
                             for p in ALL_PREFIXES)


def grade_answer(gold: str, user_answer: str) -> tuple[bool, str]:
    """Grade a separable-verb answer against *gold* (``"stehe … auf"`` /
    ``"verstehe"``).  Returns ``(is_correct, error_tags)``; see the module doc."""
    from german_pipeline.drills import CLOZE_PART_SEP

    toks = _tokens(user_answer)
    parts = [p.strip().lower() for p in gold.split(CLOZE_PART_SEP.strip()) if p.strip()]
    if not toks:
        return False, ""

    if len(parts) == 2:                          # separable: finite + prefix
        finite, prefix = parts
        if len(toks) == 2:
            for v, p in (toks, toks[::-1]):
                ok, tags = _match(finite, v)
                if _same(p, prefix) and (ok or "umlaut" in tags.split()):
                    return ok, tags                  # right, or only an umlaut slip
            for v, p in (toks, toks[::-1]):
                if _match(finite, v)[0] and _is_prefix(p):
                    return False, "prefix"
            for v, p in (toks, toks[::-1]):
                if _same(p, prefix):
                    return False, "verb_form"
            return False, ""
        if len(toks) == 1:
            t, fp = _fold(toks[0]), _fold(prefix)
            if t == fp:
                return False, "verb_form"            # the prefix alone
            if (t.startswith(fp) or t.endswith(fp)) and len(t) > len(fp) + 2:
                return False, "word_order"           # "aufstehe": not split
            if _match(finite, toks[0])[0]:
                return False, "prefix_missing"
            other = split_prefix(toks[0], min_stem=_MIN_FORM_STEM)
            if other and _match(finite, toks[0][len(other):])[0]:
                return False, "word_order prefix"    # "anstehe"
            return False, ""
        return False, ""

    # Inseparable (or a verb used inseparably): one word.
    word = parts[0] if parts else ""
    prefix = split_prefix(word, INSEPARABLE | TWO_WAY, _MIN_FORM_STEM) if word else None
    stem = word[len(prefix):] if prefix else None
    if len(toks) == 1:
        ok, tags = _match(word, toks[0])
        if ok or "umlaut" in tags.split():
            return ok, tags
        if stem:
            if _match(stem, toks[0])[0]:
                return False, "prefix_missing"
            other = split_prefix(toks[0], min_stem=_MIN_FORM_STEM)
            if other and other != prefix and _match(stem, toks[0][len(other):])[0]:
                return False, "prefix"
        return False, ""
    if len(toks) == 2 and stem:
        for v, p in (toks, toks[::-1]):
            if _is_prefix(p) and _match(stem, v)[0]:
                return False, "word_order" if _same(p, prefix) else "word_order prefix"
        if any(_match(word, t)[0] for t in toks):
            return False, "word_order"           # "verstehe auf": nothing splits off
    return False, ""


def feedback_note(is_correct: bool, error_tags: str, expected: str) -> Optional[str]:
    """One friendly line explaining the position rule for a flagged answer."""
    from german_pipeline.drills import CLOZE_PART_SEP

    tags = set((error_tags or "").split())
    if is_correct or not tags & {"word_order", "prefix", "prefix_missing", "verb_form"}:
        return None
    parts = [p.strip() for p in expected.split(CLOZE_PART_SEP.strip()) if p.strip()]
    if len(parts) == 2:
        finite, prefix = parts
        if "word_order" in tags:
            what = (f"{prefix}- can go either way; in this verb it splits off"
                    if prefix.lower() in TWO_WAY else f"{prefix}- is a separable prefix")
            return (f"{what}: the conjugated verb ({finite}) takes position 2 (position 1 "
                    f"in a question or command) and {prefix} goes to the end of the clause.")
        if "prefix" in tags:
            return f"The verb part is right; the prefix here is {prefix}- ({finite} … {prefix})."
        if "prefix_missing" in tags:
            return f"{finite} needs its prefix here: {prefix} goes to the end of the clause."
        return f"The prefix is right; the verb form here is {finite}."
    word = parts[0] if parts else expected
    prefix = split_prefix(word, INSEPARABLE | TWO_WAY, _MIN_FORM_STEM)
    if not prefix:
        return None
    if "word_order" in tags:
        p = prefix.lower()
        if p in TWO_WAY:
            return (f"{p}- can be separable or not; in this verb it stays attached, so {word} "
                    "stays in one piece and the last gap stays empty.")
        return (f"{p}- is an inseparable prefix: it never splits off, so {word} stays in "
                "one piece and the last gap stays empty.")
    if "prefix_missing" in tags:
        return f"The prefix {prefix.lower()}- stays attached here: {word}."
    return f"The prefix here is {prefix.lower()}-: {word}."
