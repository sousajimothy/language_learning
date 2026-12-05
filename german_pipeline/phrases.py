"""
german_pipeline.phrases
~~~~~~~~~~~~~~~~~~~~~~~
Was a multi-word phrase used in a text, in whatever form?  (issue #92)

The AI tutor (:mod:`german_pipeline.tutor`) asks the learner to use some of
their own words, and many of those are phrases: "Den Rhythmus beibehalten",
"sich auf etwas freuen", "Asyl beantragt", "keine Ausrede".  Real sentences
change their form ("…, den Rhythmus beizubehalten", "Ich behalte den Rhythmus
bei", "Ich freue mich darauf"), so an exact match almost never happens.

:func:`compile_phrase` turns the stored phrase into the words that must
appear; :func:`phrase_used` checks a text.  A phrase counts as used when every
required word appears **in one sentence**, in any order and in any form:

* **open words** (nouns, adjectives, verbs, adverbs that aren't function
  words): any inflected form.  Nouns and adjectives match through a stem that
  ignores umlauts and endings (``Glücksspiele`` ~ ``Glücksspiel``,
  ``Vögel`` ~ ``Vogel``, ``Häuser`` ~ ``Haus``, ``inneren`` ~ ``innerer``).
  A word that is a form of a verb (infinitive, participle or finite form:
  ``beibehalten``, ``beantragt``, ``erstellt``, ``gestohlen``) matches every
  form of that verb from :func:`reader.verb_forms`, including the
  zu-infinitive and the split separable verb (``behalte … bei``, through the
  Reader's clause analysis);
* **prepositions** are required, but contractions and da-/wo- forms count
  (``im`` = ``in dem``, ``zum``, ``darauf``, ``wofür``);
* **negation and quantifiers** (``kein``, ``nicht``, ``nie``, ``jeder``,
  ``alle``, ``viele``, ``dieser`` …) are required in any ending, so
  "auf keinen Fall" is not "auf jeden Fall";
* **auxiliaries and modals** (sein, haben, werden, können, …) are left out when
  the phrase has another verb ("er wurde überfallen", "aufgewertet werden"),
  otherwise they are its verb and required ("Verständnis haben für");
* **left out**: articles, pronouns, possessives, ``sich``, placeholders
  (``etwas``, ``jdm.``, ``jemanden`` …) and numbers, so "den" vs "dem" or
  "meinen" vs "einen" doesn't matter.

Alternatives are understood: ``geklaut/ gestohlen``, ``aufgewertet/
abgewertet werden`` (the slash swaps the word next to it), ``die Gemeinde/die
Kommune`` and ``Streuen - gestreut``; a gloss after ``=`` and text in
parentheses are ignored.  A phrase that would need only function words
("das habe ich") is not compiled: the caller keeps its exact match.

Pure rules, no NLP package and no LLM call; the Reader page does not use this
(it does not mark phrases).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

from german_pipeline import reader
from german_pipeline.sep_verbs import ALL_PREFIXES, INSEPARABLE

# ---------------------------------------------------------------------------
# Word classes
# ---------------------------------------------------------------------------

#: Stand-ins for "something / someone" in dictionary phrases: never required.
PLACEHOLDERS = frozenset("""
    etwas etw jemand jemanden jemandem jemandes jd jdn jdm jds sich einander
    irgendwas irgendwer irgendwen irgendwem
""".split())

#: Articles, pronouns and possessives: never required (they change with the sentence).
_SKIP = frozenset("""
    der die das den dem des ein eine einen einem einer eines
    ich du er sie es wir ihr mich dich uns euch mir dir ihm ihn ihnen man
    mein meine meinen meinem meiner meines dein deine deinen deinem deiner deines
    sein seine seinen seinem seiner seines ihre ihren ihrem ihrer ihres
    unser unsere unseren unserem unserer unseres euer eure euren eurem eurer
""".split())

#: Negation and quantifiers: required, in any ending (``keine`` = ``keinen``).
_FAMILIES = ("kein", "jed", "all", "viel", "dies", "manch", "beid", "solch", "welch", "jen")
_FAMILY_ENDINGS = ("", "e", "en", "em", "er", "es")
_NEGATION = frozenset("nicht nie niemals nichts nirgends".split())

PREPOSITIONS = frozenset("""
    in an auf aus bei mit nach seit von zu für durch gegen ohne um bis über unter vor hinter
    neben zwischen trotz wegen während statt anstatt binnen innerhalb außerhalb gegenüber
    laut dank entlang außer samt ab
""".split())

#: Contractions of a preposition and an article.
CONTRACTIONS = {
    "im": "in", "ins": "in", "am": "an", "ans": "an", "zum": "zu", "zur": "zu", "vom": "von",
    "beim": "bei", "fürs": "für", "ums": "um", "aufs": "auf", "durchs": "durch",
    "übers": "über", "unters": "unter", "vors": "vor", "hinters": "hinter",
}

#: Auxiliaries and modals.
AUXILIARIES = ("sein", "haben", "werden", "können", "müssen", "dürfen", "wollen", "sollen", "mögen")

_WORD = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")


@lru_cache(maxsize=1)
def _aux_forms() -> dict[str, str]:
    """form → auxiliary infinitive (``wurde`` → ``werden``)."""
    out: dict[str, str] = {}
    for inf in AUXILIARIES:
        for f in reader.verb_forms(inf).forms:
            out.setdefault(f, inf)
    out["sein"] = "sein"
    return out


def _family(word: str) -> Optional[str]:
    """The quantifier/negation family *word* belongs to (``keinen`` → ``kein``)."""
    if word in _NEGATION:
        return word
    for stem in _FAMILIES:
        if word.startswith(stem) and word[len(stem):] in _FAMILY_ENDINGS:
            return stem
    return None


def _prep_forms(prep: str) -> frozenset[str]:
    """``auf`` → ``auf aufs darauf worauf drauf``; ``in`` → ``in im ins darin worin``."""
    forms = {prep} | {c for c, p in CONTRACTIONS.items() if p == prep}
    vowel = prep[:1] in "aeiouäöü"
    for head in ("da", "wo"):
        forms.add(head + ("r" if vowel else "") + prep)
    if vowel:
        forms.add("dr" + prep)
    return frozenset(forms)


# ---------------------------------------------------------------------------
# Stems and verbs
# ---------------------------------------------------------------------------

_ENDINGS = ("nen", "ern", "en", "em", "er", "es", "e", "n", "s")
_ADJ_ENDINGS = ("e", "en", "em", "er", "es")
_UMLAUT = str.maketrans("äöü", "aou")


def stems(word: str) -> frozenset[str]:
    """Umlaut-free keys of *word* with and without one ending:
    ``Glücksspiele`` → ``{glucksspiele, glucksspiel}``.  Two words of one
    noun or adjective share a key (``Häuser`` / ``Haus``: ``haus``)."""
    w = reader.norm(word).translate(_UMLAUT)
    out = {w}
    for e in _ENDINGS:
        if w.endswith(e) and len(w) - len(e) >= 3:
            base = w[: -len(e)]
            out.add(base)
            if e in _ADJ_ENDINGS:                      # niedrig-er-es, niedrig-st-en
                for c in ("er", "est", "st"):
                    if base.endswith(c) and len(base) - len(c) >= 3:
                        out.add(base[: -len(c)])
    return frozenset(out)


@lru_cache(maxsize=1)
def _strong_index() -> dict[str, frozenset[str]]:
    """Unprefixed form of a table verb → infinitives (``stahl`` → ``stehlen``)."""
    idx: dict[str, set[str]] = {}
    for inf in reader.STRONG_VERBS:
        vf = reader.verb_forms(inf)
        for f in vf.forms:
            idx.setdefault(f, set()).add(inf)
        for p in vf.participles:                       # after an inseparable prefix: "-fallen"
            if p.startswith("ge"):
                idx.setdefault(p[2:], set()).add(inf)
    return {k: frozenset(v) for k, v in idx.items()}


_WEAK_SUFFIXES = ("eten", "test", "tet", "ten", "te", "est", "et", "st", "t", "en", "e", "n", "")


@lru_cache(maxsize=4096)
def verb_lemmas(word: str) -> frozenset[str]:
    """Infinitives *word* is a form of: ``beantragt`` → ``beantragen``,
    ``gesät`` → ``säen``, ``überfallen`` → ``überfallen``, ``stahl`` →
    ``stehlen``.  Each candidate is checked against :func:`reader.verb_forms`."""
    w = reader.norm(word)
    if len(w) < 3 or not w.isalpha():
        return frozenset()
    cands: set[str] = set()
    if w.endswith("n") and len(w) >= 4:
        cands.add(w)
    for prefix in [""] + sorted(p for p in ALL_PREFIXES if w.startswith(p) and len(w) > len(p) + 2):
        rest = w[len(prefix):]
        for inf in _strong_index().get(rest, ()):
            cands.add(prefix + inf)
        if rest.startswith("ge") and len(rest) > 4:
            for inf in _strong_index().get(rest, ()):
                cands.add(prefix + inf)
        for suf in _WEAK_SUFFIXES:
            if suf and not rest.endswith(suf):
                continue
            stem = rest[: len(rest) - len(suf)] if suf else rest
            for s in {stem, stem[2:] if stem.startswith("ge") and len(stem) >= 4 else stem}:
                if len(s) >= 2:
                    cands |= {prefix + s + "en", prefix + s + "n"}
    out = set()
    for c in cands:
        if len(w) < 4 and c in (w + "en", w + "n"):
            continue                                   # "und" is no imperative of "unden"
        if len(c) >= 4 and c.endswith("n") and w in reader.verb_forms(c).forms:
            out.add(c)
    return frozenset(out)


#: Weak verbs that often carry a particle written together with them
#: (``kennenlernen``, ``kaputtmachen``); table verbs count too (``schiefgehen``).
_PARTICLE_BASES = frozenset("""
    machen stellen legen lernen setzen holen spielen sagen kriegen hören
""".split())


@lru_cache(maxsize=1024)
def particle_verb(inf: str) -> Optional[tuple[str, str]]:
    """``(particle, base)`` of a verb with a particle the Reader doesn't know as a
    prefix: ``schiefgehen`` → ``("schief", "gehen")``, ``kennenlernen`` →
    ``("kennen", "lernen")``.  ``None`` for prefixed and simple verbs."""
    if any(inf.startswith(p) for p in ALL_PREFIXES):
        return None
    for k in range(3, len(inf) - 3):
        head, base = inf[:k], inf[k:]
        if base in reader.STRONG_VERBS or base in _PARTICLE_BASES:
            return head, base
    return None


def _is_participle(word: str, lemmas: frozenset[str]) -> bool:
    """*word* is a past participle (strong evidence that the phrase has a verb)."""
    w = word.lower()
    if len(w) < 5:
        return False
    for lem in lemmas:
        if w in reader.verb_forms(lem).participles and (
                w.startswith("ge") or w.endswith("iert") or "ge" in w[:8]
                or any(w.startswith(p) for p in INSEPARABLE | {"über", "unter", "durch", "wider", "um"})):
            return True
    return False


# ---------------------------------------------------------------------------
# Compiling a phrase
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Word:
    """One required word of a phrase."""

    text: str                         # as stored, lower case
    kind: str                         # "open" | "prep" | "family" | "aux" | "literal"
    forms: frozenset[str] = frozenset()
    stems: frozenset[str] = frozenset()
    verbs: frozenset[str] = frozenset()   # infinitives (open words and auxiliaries)
    #: particle → finite forms of the base verb, for particles that aren't
    #: Reader prefixes ("ging … schief")
    particles: tuple[tuple[str, frozenset[str]], ...] = ()


def _alternatives(phrase: str) -> list[list[str]]:
    """Word lists of the alternatives in *phrase* (see the module docstring)."""
    s = (phrase or "").replace("’", "'").split("=")[0]
    inner = re.sub(r"\([^)]*\)", " ", s)
    s = inner if _WORD.search(inner) else s.replace("(", " ").replace(")", " ")
    alts: list[list[str]] = []
    for chunk in re.split(r"\s[-–]\s", s):
        parts = [_WORD.findall(p) for p in chunk.split("/")]
        parts = [p for p in parts if p]
        if not parts:
            continue
        cur = [parts[0]]
        for nxt in parts[1:]:
            new = []
            for left in cur:
                if len(left) == len(nxt):
                    new += [left, nxt]
                elif len(nxt) == 1 or len(left) == 1:
                    if len(left) == 1:
                        new += [left + nxt[1:], nxt]
                    else:
                        new += [left, left[:-1] + nxt]
                else:
                    new += [left, nxt]
            cur = new
        for c in cur:
            if c not in alts:
                alts.append(c)
    return alts


def _compile_words(words: list[str]) -> Optional[tuple[Word, ...]]:
    aux = _aux_forms()
    lows = [reader.norm(w) for w in words]
    has_verb = False
    for i, (w, low) in enumerate(zip(words, lows)):
        if low in _SKIP or low in PLACEHOLDERS or low in aux or low in reader.COMMON_WORDS:
            continue
        if _family(low) or low in PREPOSITIONS or low in CONTRACTIONS:
            continue
        lem = verb_lemmas(low) if w[:1].islower() or i == 0 else frozenset()
        if _is_participle(low, lem) or (i == len(words) - 1 and w[:1].islower()
                                        and low.endswith(("en", "ern", "eln")) and low in lem):
            has_verb = True
    out: list[Word] = []
    for i, (w, low) in enumerate(zip(words, lows)):
        if low in PLACEHOLDERS:
            continue
        # "sein" is a possessive, except as the last word ("offen sein").
        if (low == "sein" and i == len(words) - 1) or (low in aux and low not in _SKIP):
            if not has_verb:
                inf = aux[low]
                out.append(Word(low, "aux", frozenset(reader.verb_forms(inf).forms), verbs=frozenset({inf})))
            continue
        if low in _SKIP:
            continue
        fam = _family(low)
        if fam:
            forms = {fam} if fam in _NEGATION else {fam + e for e in _FAMILY_ENDINGS}
            out.append(Word(low, "family", frozenset(forms)))
            continue
        if low in PREPOSITIONS or low in CONTRACTIONS:
            prep = CONTRACTIONS.get(low, low)
            out.append(Word(prep, "prep", _prep_forms(prep)))
            continue
        if low in reader.COMMON_WORDS:
            out.append(Word(low, "literal", frozenset({low})))
            continue
        noun_inside = w[:1].isupper() and i > 0
        lem = frozenset() if noun_inside else verb_lemmas(low)
        forms = {low} | reader.noun_forms(low) | reader.adjective_forms(low)
        particles = []
        for inf in lem:
            forms |= reader.verb_forms(inf).forms
            pv = particle_verb(inf)
            if pv:
                head, base = pv
                bvf = reader.verb_forms(base)
                forms |= {head + f for f in bvf.finite} | {head + "zu" + base}
                forms |= {head + p + e for p in bvf.participles for e in ("",) + _ADJ_ENDINGS}
                particles.append((head, bvf.finite))
        out.append(Word(low, "open", frozenset(forms), stems(low), lem, tuple(particles)))
    if not out or not any(x.kind == "open" for x in out) and len(out) < 2:
        return None
    return tuple(out)


@lru_cache(maxsize=2048)
def compile_phrase(phrase: str) -> tuple[tuple[Word, ...], ...]:
    """The alternatives of *phrase*, each a tuple of required words; ``()``
    when the phrase needs only function words, and for single words (also as
    alternatives like ``geklaut/ gestohlen``: the Reader's head words), except
    a verb with a particle the Reader doesn't split (``kennenlernen``)."""
    out = []
    for words in _alternatives(phrase):
        if not words:
            continue
        if len(words) == 1:
            low = reader.norm(words[0])
            # The one single word the Reader misses: a verb with a particle it
            # doesn't know as a prefix ("Ich lerne sie kennen").
            if not any(particle_verb(inf) for inf in verb_lemmas(low) if inf == low):
                continue
        c = _compile_words(words)
        if c and c not in out:
            out.append(c)
    return tuple(out)


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _sentences_of(word: Word, tokens: list[reader.Token], split_hits: dict[int, set[int]],
                  index: int) -> set[int]:
    """Sentences of the tokens that are a form of *word*."""
    hit = set(split_hits.get(index, ()))
    for t in tokens:
        if t.kind != "word":
            continue
        n = reader.norm(t.text)
        if n in word.forms or (word.stems and stems(n) & word.stems):
            hit.add(t.sentence)
    return hit


def _split_hits(words: tuple[Word, ...], tokens: list[reader.Token]) -> dict[int, set[int]]:
    """Sentences where a separable verb of *words* stands split (``behalte … bei``)."""
    items, owner = [], {}
    for i, w in enumerate(words):
        for inf in w.verbs:
            vid = len(items) + 1
            owner[vid] = i
            items.append({"id": vid, "de": inf, "de_mit_artikel": inf, "word_type": "verb",
                          "notes": "", "plural": None, "box": None, "due_date": None, "en": ""})
    if not items:
        return {}
    lex = reader.build_lexicon(items)
    for vid, i in owner.items():
        for head, finite in words[i].particles:
            bucket = lex.splits.setdefault(head, {})
            for f in finite:
                bucket.setdefault(f, []).append(vid)
    if not lex.splits:
        return {}
    for t in tokens:
        t.vocab_id = t.group = None
    reader.analyse_tokens(tokens, lex)
    out: dict[int, set[int]] = {}
    for t in tokens:
        if t.group is not None and t.vocab_id in owner:
            out.setdefault(owner[t.vocab_id], set()).add(t.sentence)
    return out


def phrase_used(phrase: str, text: str) -> Optional[bool]:
    """Whether *phrase* is used in *text* (see the module docstring);
    ``None`` when the phrase can't be compiled (use an exact match)."""
    alts = compile_phrase(phrase)
    if not alts:
        return None
    tokens, _ = reader.tokenize(text or "")
    for words in alts:
        splits = _split_hits(words, tokens)
        common: Optional[set[int]] = None
        for i, w in enumerate(words):
            s = _sentences_of(w, tokens, splits, i)
            common = s if common is None else common & s
            if not common:
                break
        if common:
            return True
    return False
