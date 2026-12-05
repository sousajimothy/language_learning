"""
german_pipeline.grade
~~~~~~~~~~~~~~~~~~~~~
Answer grading for vocabulary drills.

Grading strategy
----------------
**Article drills** are always graded with strict normalised equality — the
user either knows the article or they don't.

**Umlauts and ß** (typed drills, issue #33): writing ``ae``/``oe``/``ue``
for ``ä``/``ö``/``ü`` or ``ss`` for ``ß`` is accepted (``"Tuer"`` for
``"Tür"``) and flagged.  A missing, extra or wrong umlaut/ß is a mistake
(``"Tur"``, ``"schon"`` for ``"schön"``, ``"Mütter"`` for ``"Mutter"``):
umlauts change meaning and plural forms in German.

**Small typos** (``en_to_de`` and ``cloze``, issue #33): a word of at least
``_TYPO_MIN_LEN`` letters may have one slip (two from ``_TYPO_TWO_LEN``
letters) — a wrong, missing, extra or swapped letter — and still count as
correct, flagged ``"typo"``.  Shorter words (articles, pronouns, ``auf``)
must be exact, the last ``_TYPO_FIXED_END`` letters of each word must match
(endings carry the grammar: ``Katze``/``Katzen``, ``stehe``/``steht``), and
a slip that touches an umlaut or ß is an umlaut mistake, not a typo.

**Other short answers** (normalised gold length
< ``_STRICT_LENGTH_THRESHOLD`` characters) use strict equality, because
other character differences in a short answer are genuine mistakes.

**Long ``en_to_de`` answers** (normalised gold ≥ threshold) use fuzzy
similarity via ``difflib.SequenceMatcher`` so that small typos or punctuation
differences in full sentences don't cause an instant fail:

* ``ratio ≥ _CORRECT_RATIO``                  → **correct**
* ``_NEAR_MISS_RATIO ≤ ratio < _CORRECT_RATIO`` → **near miss** (incorrect,
  but flagged distinctly so the CLI can give encouraging feedback)
* ``ratio < _NEAR_MISS_RATIO``                 → **incorrect**

Error tags
----------
``""``           Correct answer (any mode), or incorrect long answer below
                 the near-miss threshold.
``"article"``    Wrong article on an ``"article"`` drill.
``"near_miss"``  Fuzzy answer in the near-miss band (0.80 ≤ ratio < 0.92).
``"typo"``       Correct with a small typo (show the right spelling).
``"umlaut"``     Umlaut/ß issue: correct when written as ae/oe/ue/ss,
                 otherwise a mistake.
``"word_order"`` / ``"prefix"`` / ``"prefix_missing"`` / ``"verb_form"``
                 ``sep_verb`` drills only (:mod:`german_pipeline.sep_verbs`).
``"word_count"`` ``grammar_form`` drills only (:mod:`german_pipeline.explainers`):
                 a different number of words than the gaps.

:func:`feedback_note` turns the tags into one short line for any UI.

Languages (issue #101)
----------------------
The normaliser and the accent policy come from the answer's language
profile (:mod:`german_pipeline.languages`); the rules above are German's.
French uses the same steps with its own letters: ``oe``/``ae`` for
``œ``/``æ`` is accepted, a missing or wrong accent is a mistake, tagged
``"accent"``.
"""

from __future__ import annotations

import difflib

from german_pipeline import languages

# ---------------------------------------------------------------------------
# Tuneable constants
# ---------------------------------------------------------------------------

#: Normalised gold-answer length below which strict equality is enforced.
_STRICT_LENGTH_THRESHOLD: int = 25

#: Fuzzy-match ratio at or above which an answer is counted as correct.
_CORRECT_RATIO: float = 0.92

#: Fuzzy-match ratio at or above which an answer is counted as a near miss.
_NEAR_MISS_RATIO: float = 0.80

#: Shortest word (letters) that may contain a typo; shorter words must be exact.
_TYPO_MIN_LEN: int = 5

#: Words at least this long may contain two typos.
_TYPO_TWO_LEN: int = 10

#: Trailing letters of a word that must match (German endings carry grammar).
_TYPO_FIXED_END: int = 2

#: Drill types whose typed answers get typo tolerance.
_TYPO_DRILLS: frozenset[str] = frozenset({"en_to_de", "cloze", "contrast"})

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_GERMAN = languages.get("de")


def _normalize(s: str, profile: languages.Profile = _GERMAN) -> str:
    """The profile's answer normaliser.  German: strip, collapse internal
    whitespace, and lower-case (``lower()`` so that ``ß`` survives)."""
    return profile.normalize(s)


def _translit(s: str, profile: languages.Profile = _GERMAN) -> str:
    """The accepted way to type without the special letters
    (German: ä → ae, ö → oe, ü → ue, ß → ss)."""
    return profile.accent.transliterate(s)


def _strip_umlauts(s: str, profile: languages.Profile = _GERMAN) -> str:
    """Key that ignores the marks (``schön`` = ``schon`` = ``schoen``;
    ``ß`` counts as ``ss``)."""
    return profile.accent.strip(s)


def _edit_distance(a: str, b: str) -> int:
    """Optimal string alignment distance: insert, delete, substitute, swap."""
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


def _typo_check(gold: str, user: str, profile: languages.Profile = _GERMAN) -> str | None:
    """``"typo"`` when *user* is *gold* with small slips, the accent tag
    (German ``"umlaut"``) when a slip touches an umlaut/ß (an accented
    letter), else ``None``.  Both are normalised already."""
    g_words, u_words = gold.split(" "), user.split(" ")
    if len(g_words) != len(u_words):
        return None
    umlaut = False
    marked = profile.accent.chars
    for g, u in zip(g_words, u_words):
        if _translit(g, profile) == _translit(u, profile):
            continue
        if len(g) < _TYPO_MIN_LEN or g[-_TYPO_FIXED_END:] != u[-_TYPO_FIXED_END:]:
            return None
        allowed = 2 if len(g) >= _TYPO_TWO_LEN else 1
        if _edit_distance(g, u) > allowed:
            return None
        ops = difflib.SequenceMatcher(None, g, u, autojunk=False).get_opcodes()
        if any(tag != "equal" and any(c in marked for c in g[i1:i2] + u[j1:j2])
               for tag, i1, i2, j1, j2 in ops):
            umlaut = True
    return profile.accent.tag if umlaut else "typo"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def grade(
    drill_type: str,
    gold_answer: str,
    user_answer: str,
    language: str | None = None,
) -> tuple[bool, str, float | None]:
    """Grade *user_answer* against *gold_answer* for the given *drill_type*.

    *language* (default German) picks the normaliser and accent policy
    (:mod:`german_pipeline.languages`).

    Parameters
    ----------
    drill_type:
        One of ``"en_to_de"``, ``"article"``, ``"cloze"``.
    gold_answer:
        The expected correct answer (as returned by ``drills.pick_drill``).
    user_answer:
        The raw string typed by the user.

    Returns
    -------
    ``(is_correct, error_tags, similarity)``
        ``is_correct`` — ``True`` when the answer is correct.

        ``error_tags`` — one of:

        * ``""``          correct answer, or incorrect below near-miss
        * ``"article"``   wrong article drill answer
        * ``"near_miss"`` fuzzy answer in the 0.80 – 0.92 band
        * ``"typo"``      correct with a small typo
        * ``"umlaut"``    umlaut/ß issue (correct if written ae/oe/ue/ss);
          French: ``"accent"``

        ``similarity`` — ``float`` in [0, 1] when a
        ``SequenceMatcher`` ratio was computed (fuzzy mode, non-exact
        result); ``None`` for strict-mode comparisons or exact matches
        (no ratio needed).
    """
    # ── Separable / inseparable verbs (issue #38): own rules ──────────────
    if drill_type == "sep_verb":
        from german_pipeline import sep_verbs
        ok, tags = sep_verbs.grade_answer(gold_answer, user_answer)
        return ok, tags, None

    # ── Grammar explainer exercises (issue #42): words in any order ───────
    if drill_type == "grammar_form":
        from german_pipeline import explainers
        ok, tags = explainers.grade_answer(gold_answer, user_answer)
        return ok, tags, None

    profile = languages.get(language)
    tag = profile.accent.tag
    norm_gold = _normalize(gold_answer, profile)
    norm_user = _normalize(user_answer, profile)

    # ── Exact match short-circuits everything ─────────────────────────────
    if norm_gold == norm_user:
        return True, "", None

    # ── Article drills are always strict (no fuzzy matching) ──────────────
    if drill_type == "article":
        return False, "article", None

    # ── Umlauts / ß: ae-oe-ue-ss accepted, missing or wrong ones not ──────
    if _translit(norm_gold, profile) == _translit(norm_user, profile):
        return True, tag, None
    if _strip_umlauts(norm_gold, profile) == _strip_umlauts(norm_user, profile):
        return False, tag, None

    # ── Small typos in typed words ────────────────────────────────────────
    if drill_type in _TYPO_DRILLS:
        slip = _typo_check(norm_gold, norm_user, profile)
        if slip == "typo":
            return True, "typo", None
        if slip == tag:
            return False, tag, None

    # ── Short answers: strict equality only ───────────────────────────────
    if len(norm_gold) < _STRICT_LENGTH_THRESHOLD:
        return False, "", None

    # ── Long answers: fuzzy similarity ────────────────────────────────────
    ratio: float = difflib.SequenceMatcher(None, norm_user, norm_gold).ratio()

    if ratio >= _CORRECT_RATIO:
        return True, "", ratio

    if ratio >= _NEAR_MISS_RATIO:
        return False, "near_miss", ratio

    return False, "", ratio


def feedback_note(is_correct: bool, error_tags: str, expected: str,
                  item: dict | None = None, language: str | None = None) -> str | None:
    """One short line explaining a flagged answer, or ``None``.

    Shared by the phone app (through the API), the Practice page and the CLI
    so every UI words typo and umlaut feedback the same way.  With *item*, a
    wrong answer to a grammar explainer exercise (issue #42) gets the rule
    the exercise practises, and any answer to a contrast card (issue #45)
    the explanation of the correction.  The accent wording comes from the
    language profile (*language*, else the item's, else German).
    """
    tags = set((error_tags or "").split())
    if item is not None:
        from german_pipeline import contrast, explainers
        rule_note = explainers.feedback_note(item, is_correct, error_tags, expected)
        if rule_note:
            return rule_note
        # Contrast cards (issue #45): the tutor's explanation after every answer.
        contrast_note = contrast.feedback_note(item, is_correct, error_tags, expected)
        if contrast_note:
            return contrast_note
    from german_pipeline import sep_verbs   # sep_verbs imports this module
    sep_note = sep_verbs.feedback_note(is_correct, error_tags, expected)
    if sep_note:
        return sep_note
    if "typo" in tags and is_correct:
        return f"Accepted with a small typo. Spelling: {expected}"
    profile = languages.get(language) if language else (
        languages.for_item(item) if item is not None else languages.get())
    if profile.accent.tag in tags:
        if is_correct:
            return profile.accent.accepted_note.format(expected=expected)
        return profile.accent.mistake_note.format(expected=expected)
    return None
