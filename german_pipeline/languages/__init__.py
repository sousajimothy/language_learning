"""
german_pipeline.languages
~~~~~~~~~~~~~~~~~~~~~~~~~
One profile per language the app teaches (issue #101): everything that
differs between German and French lives here, so drills, grading, imports,
speech and the phone app ask the profile instead of hard-coding German.

Adding a language
-----------------
Write one module in this package, e.g. ``es.py``, that defines a module-level
``PROFILE = Profile(...)`` with ``code="es"``.  It is found automatically (no
list to update).  Rows of that language carry ``vocab_items.language = "es"``
(schema v6, issue #100).  ``docs/LANGUAGES.md`` lists what each field is for.

Drill types keep their names in every language (see ``docs/LANGUAGES.md``):
``en_to_de`` means "English → the item's language", ``article`` "the item's
article"; the item's language picks the profile.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Optional

#: Language of an item or request that does not say (German, as before #95).
DEFAULT: str = "de"

_WHITESPACE_RE = re.compile(r"\s+")


def collapse_lower(s: str) -> str:
    """Strip, collapse internal whitespace, and lower-case *s*.

    ``lower()`` rather than ``casefold()`` so that ``ß`` survives and can be
    told apart from ``ss`` (casefold turns ``ß`` into ``ss``).
    """
    return _WHITESPACE_RE.sub(" ", s.strip()).lower()


def strip_marks(s: str) -> str:
    """Remove combining accents (``é`` → ``e``, ``ç`` → ``c``)."""
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if not unicodedata.combining(c))


@dataclass(frozen=True)
class AccentPolicy:
    """How grading treats the language's special letters (``grade.py``).

    * an answer equal to the gold once both are transliterated (``translit``,
      e.g. German ``ae`` for ``ä``) is **correct**, tagged ``tag``;
    * an answer equal once the marks are removed (``strip``) is a
      **mistake**, tagged ``tag`` (a missing or wrong mark changes the word);
    * a typo that touches one of ``chars`` is the same mistake, not a typo.
    """

    chars: str                       # letters whose marks matter
    translit: dict[str, str]         # accepted ways to type them without the mark
    strip: Callable[[str], str]      # key that ignores the marks (after translit)
    tag: str                         # error tag
    accepted_note: str               # "{expected}": correct, typed with translit
    mistake_note: str                # "{expected}": missing or wrong mark

    def transliterate(self, s: str) -> str:
        return s.translate(str.maketrans(self.translit)) if self.translit else s


@dataclass(frozen=True)
class Profile:
    """Everything language-specific about one taught language."""

    code: str                        # ``vocab_items.language`` value: "de", "fr"
    name: str                        # English name: "German"
    native_name: str                 # "Deutsch"
    label: str                       # short label for switches: "DE"

    # ── Articles and gender ──────────────────────────────────────────────
    #: Article prefixes of a dictionary form (``de_mit_artikel``), longest
    #: first where one is a prefix of another.  A prefix ending in a letter
    #: is followed by a space ("der Hund"); one ending in an apostrophe is
    #: not ("l'école").
    article_prefixes: tuple[str, ...]
    #: Article → gender (``masculine`` / ``feminine`` / ``neuter`` / ``plural``);
    #: articles that do not show the gender (French ``l'``) are left out.
    genders: dict[str, str]
    #: The options of an article drill, in a fixed order.  Only a noun whose
    #: article is one of them gets an article drill.
    article_choices: tuple[str, ...]
    indefinite_articles: tuple[str, ...]
    #: Leading words stripped before comparing terms for duplicates (Chat
    #: Import, after punctuation became spaces): every article form,
    #: reflexive pronouns.  Includes the trailing whitespace.
    term_prefix_re: str

    # ── Nouns ────────────────────────────────────────────────────────────
    noun_notes_re: re.Pattern[str]   # notes that mark a noun
    #: SQL predicate on ``notes`` / ``de_mit_artikel`` (no table alias) that
    #: matches nouns; used by the article boost in ``storage``.
    noun_sql: str

    # ── Answers ──────────────────────────────────────────────────────────
    normalize: Callable[[str], str]  # answer normaliser used by ``grade.py``
    accent: AccentPolicy
    accent_keys: tuple[str, ...]     # on-screen keys under typed answers

    # ── Wording ──────────────────────────────────────────────────────────
    greetings: tuple[str, str, str]  # morning (< 11 h), day (< 18 h), evening
    ui: dict[str, str] = field(default_factory=dict)

    # ── Speech ───────────────────────────────────────────────────────────
    tts_voice: str = "marin"
    tts_instructions: dict[str, str] = field(default_factory=dict)   # "word" / "sentence"

    # ── Prompts ──────────────────────────────────────────────────────────
    #: Fragments for LLM prompts: ``language`` (English name used in prompts),
    #: ``levels`` (level wording), ``key_word`` / ``key_word_article``
    #: (JSON keys of the word and its dictionary form).
    prompt: dict[str, str] = field(default_factory=dict)
    #: Suggested topics of an AI tutor chat, in the language (``tutor``, #119).
    tutor_topics: tuple[str, ...] = ()

    #: Elision (French): a short article that becomes ``elided`` before a
    #: vowel sound ("le" → "l'").  Empty: the language does not elide.
    elides: tuple[str, ...] = ()
    elided: str = ""
    #: Words starting with an "h" that is pronounced as a consonant
    #: (French *h aspiré*: "le héros", not "l'héros").
    h_aspire: frozenset[str] = frozenset()

    # ── Behaviour ────────────────────────────────────────────────────────
    def split_article(self, text: str) -> Optional[tuple[str, str]]:
        """``"der Hund"`` → ``("der", "Hund")``, ``"l'école"`` → ``("l'", "école")``.

        The article comes back lower-cased (typographic apostrophes as
        ``'``), the noun with its casing.  ``None`` without an article.
        """
        lower = text.lower().replace("’", "'")
        for art in self.article_prefixes:
            prefix = art if art.endswith("'") else art + " "
            if lower.startswith(prefix) and len(text) > len(prefix):
                return art, text[len(prefix):]
        return None

    def gender_of(self, article: str) -> Optional[str]:
        return self.genders.get(article.lower().replace("’", "'"))

    def starts_with_vowel_sound(self, word: str) -> bool:
        w = word.strip().lower()
        if not w:
            return False
        if w[0] == "h":
            return strip_marks(w).split()[0] not in self.h_aspire
        # "y" counts as a consonant ("le yaourt", "le yoga").
        return strip_marks(w[0]) in "aeiou" or w[0] in "œæ"

    def with_article(self, article: str, noun: str) -> str:
        """*noun* with *article*, elided where the language elides
        (``with_article("la", "école")`` → ``"l'école"``)."""
        if article in self.elides and self.starts_with_vowel_sound(noun):
            return f"{self.elided}{noun}"
        return f"{article} {noun}"

    def is_noun(self, item: dict) -> bool:
        """``True`` when the vocab item is identifiable as a noun.

        Either signal is enough: the notes mark a noun, or the dictionary
        form starts with an article and the rest is not a sentence.
        """
        notes = (item.get("notes") or "").strip()
        if self.noun_notes_re.search(notes):
            return True
        parsed = self.split_article((item.get("de_mit_artikel") or "").strip())
        if parsed is not None:
            noun = parsed[1]
            if "." not in noun and "!" not in noun and "?" not in noun:
                return True
        return False

    def text(self, key: str, **values: str) -> str:
        """UI wording *key* (``ui``) with ``{placeholders}`` filled in."""
        return self.ui[key].format(**values)

    def public(self) -> dict:
        """What the phone app needs (``GET /languages``)."""
        return {"code": self.code, "name": self.name, "native_name": self.native_name,
                "label": self.label, "accent_keys": list(self.accent_keys),
                "greetings": list(self.greetings),
                "ui": {k: v for k, v in self.ui.items() if k.startswith("app_")}}


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _registry() -> dict[str, Profile]:
    out: dict[str, Profile] = {}
    for mod in sorted(m.name for m in pkgutil.iter_modules(__path__) if not m.name.startswith("_")):
        profile = getattr(importlib.import_module(f"{__name__}.{mod}"), "PROFILE", None)
        if isinstance(profile, Profile):
            if profile.code != mod:
                raise ValueError(f"languages/{mod}.py defines code {profile.code!r}")
            out[profile.code] = profile
    return out


def codes() -> list[str]:
    """Every language code, German first."""
    return sorted(_registry(), key=lambda c: (c != DEFAULT, c))


def all_profiles() -> list[Profile]:
    return [_registry()[c] for c in codes()]


def get(code: Optional[str] = None) -> Profile:
    """The profile for *code* (default German).  Raises ``KeyError`` for an
    unknown code."""
    try:
        return _registry()[code or DEFAULT]
    except KeyError:
        raise KeyError(f"unknown language {code!r}; known: {', '.join(codes())}") from None


def for_item(item: dict) -> Profile:
    """The profile of a vocab item (its ``language``, German when absent)."""
    return get(item.get("language") or DEFAULT)


def noun_sql_case(language_column: str = "language") -> str:
    """SQL predicate: the row is a noun in its own language (article boost)."""
    return " OR ".join(f"({language_column} = '{p.code}' AND ({p.noun_sql}))"
                       for p in all_profiles() if p.noun_sql)
