"""
german_pipeline.contrast
~~~~~~~~~~~~~~~~~~~~~~~~
Contrast cards: "a more natural way to say it" (issue #45, reused by #41).

A contrast card is an ordinary ``vocab_items`` row that stands for one
correction of the learner's German, *wrong → right*:

==================  ==========================================================
``de``              the natural form (``"bin"``, ``"nach Hause"``)
``de_mit_artikel``  the same
``word_type``       ``"correction"``  (:data:`WORD_TYPE`, marks the row)
``notes``           ``"<explanation> · instead of: <wrong>"`` — the format
                    Chat Import already writes for a ``correction``
                    (``chat_import.build_rows``); the explanation part is
                    optional
``en``              English of the corrected sentence (or a short gloss)
examples row        optional context: the corrected sentence with
                    ``cloze = <right>`` (``storage.insert_example``)
==================  ==========================================================

Such a row gets only its own drill, ``contrast`` (like the grammar exercises
of #42): the corrected sentence with a gap where the natural form goes and
the learner's form as the hint::

    Ich ____ gestern nach Hause gegangen.
      (instead of “habe” — I went home yesterday.)

The answer is the natural form, graded like a typed cloze answer (small
typos and ae/oe/ue/ss accepted).  Every answer shows the explanation, so the
card explains rather than marks.  Without a context sentence the prompt is
``Instead of “besitzen”: ____``.  Answers are saved with
``storage.record_attempt`` like every other drill (XP, daily goal, streak,
review schedule).

Where the rows come from: the AI tutor (:mod:`german_pipeline.tutor`, source
``pipeline:tutor``).  Chat Import corrections (#41) can feed the same drill
by saving their rows with ``word_type = "correction"`` (they already have
the ``instead of:`` note) and, when the chat gives one, the corrected
sentence as an example with ``cloze`` set to the natural form.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

#: Drill type of a contrast card.
DRILL_TYPE = "contrast"
#: ``vocab_items.word_type`` of a contrast card.
WORD_TYPE = "correction"
#: How to answer, shown with the drill (phone ``help``, Practice page, CLI).
INSTRUCTION = "A more natural way to say it: type the words that go in the gap."

_GAP = "____"
_MARKER = re.compile(r"(?:^|\s*·\s*)instead of:\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Card:
    wrong: str
    right: str
    explanation: str
    sentence: str            # corrected sentence containing *right*, or ""
    sentence_en: str


def parse_notes(notes: Optional[str]) -> tuple[str, str]:
    """``(wrong, explanation)`` from a notes field, ``("", notes)`` without
    an ``instead of:`` part.

    ``"Perfekt with sein · instead of: habe"`` → ``("habe", "Perfekt with sein")``;
    the wrong form runs to the next ``" · "`` or the end.
    """
    text = (notes or "").strip()
    m = _MARKER.search(text)
    if not m:
        return "", text
    rest = text[m.end():]
    wrong, sep, after = rest.partition(" · ")
    explanation = " · ".join(p for p in (text[:m.start()].strip(" ·"), after.strip(" ·")) if p)
    return wrong.strip().strip("“”\"'"), explanation


def format_notes(wrong: str, explanation: str = "") -> str:
    """Inverse of :func:`parse_notes` (the Chat Import order: explanation first)."""
    tail = f"instead of: {wrong.strip()}"
    explanation = " ".join((explanation or "").split())
    return f"{explanation} · {tail}" if explanation else tail


def is_contrast_item(item: dict) -> bool:
    """True for a contrast card (``word_type = "correction"`` with an
    ``instead of:`` note).  Item dicts without ``word_type`` are never cards."""
    return (item.get("word_type") or "") == WORD_TYPE and bool(parse_notes(item.get("notes"))[0])


def _contains(sentence: str, part: str) -> Optional[re.Match]:
    if not sentence or not part:
        return None
    return re.search(rf"(?<!\w){re.escape(part)}(?!\w)", sentence)


def card_for(item: dict) -> Optional[Card]:
    """The card a row stands for, or ``None`` for an ordinary item.

    The context is the first example (``item["examples"]``, as the practice
    queries attach them) whose sentence contains the natural form.
    """
    if not is_contrast_item(item):
        return None
    wrong, explanation = parse_notes(item.get("notes"))
    right = (item.get("de") or item.get("de_mit_artikel") or "").strip()
    if not right:
        return None
    sentence = sentence_en = ""
    for ex in item.get("examples") or []:
        de = (ex.get("de") or "").strip()
        if _contains(de, right):
            sentence, sentence_en = de, (ex.get("en") or "").strip()
            break
    return Card(wrong, right, explanation, sentence, sentence_en)


def prompt_for(card: Card, en: str = "") -> str:
    """The drill prompt: gapped sentence, then ``(instead of “…” — English)``."""
    m = _contains(card.sentence, card.right)
    gloss = card.sentence_en or en
    hint = " — ".join(x for x in (f"instead of “{card.wrong}”", gloss) if x)
    if m:
        main = card.sentence[:m.start()] + _GAP + card.sentence[m.end():]
        return f"{main}\n  ({hint})"
    main = f"Instead of “{card.wrong}”: {_GAP}"
    return f"{main}\n  ({gloss})" if gloss else main


def make_drill(item: dict) -> Optional[tuple[str, str, str, None, None]]:
    """``(drill_type, prompt, gold, None, None)`` like
    ``drills.pick_drill_with_pool``, or ``None`` for an ordinary item."""
    card = card_for(item)
    if card is None:
        return None
    return DRILL_TYPE, prompt_for(card, (item.get("en") or "").strip()), card.right, None, None


def gold_answer(item: dict) -> Optional[str]:
    card = card_for(item)
    return card.right if card else None


def feedback_note(item: dict, is_correct: bool, error_tags: str, expected: str) -> Optional[str]:
    """The explanation, after every answer (it explains, never marks), led by
    a typo / umlaut line when there was one."""
    card = card_for(item)
    if card is None:
        return None
    from german_pipeline import grade
    lead = grade.feedback_note(is_correct, error_tags, expected) or ""
    instead = f"“{card.right}” rather than “{card.wrong}”."
    body = card.explanation or instead
    return " ".join(x for x in (lead, body) if x).strip() or None


def example_for(item: dict) -> Optional[tuple[str, str]]:
    """``(sentence, translation)`` shown after an answer."""
    card = card_for(item)
    if card is None or not card.sentence:
        return None
    return card.sentence, card.sentence_en
