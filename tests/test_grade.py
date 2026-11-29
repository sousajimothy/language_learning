"""Tests for answer grading: typos and umlaut/ß handling (issue #33)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline.grade import _edit_distance, feedback_note, grade


@pytest.mark.parametrize("gold, answer", [
    ("der Hund", "der Hund"), ("der Hund", "  DER   hund "), ("die Straße", "die straße"),
])
def test_exact_answers(gold, answer):
    assert grade("en_to_de", gold, answer) == (True, "", None)


# ── Umlauts and ß ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("gold, answer", [
    ("die Tür", "die Tuer"),            # ae/oe/ue for ä/ö/ü
    ("die Straße", "die Strasse"),      # ss for ß
    ("die Füße", "die Fuesse"),
    ("die Füße", "die Füsse"),
    ("STRASSE", "Straße"),              # ß typed where ss is the spelling
])
def test_umlaut_spelled_out_is_accepted_and_flagged(gold, answer):
    assert grade("en_to_de", gold, answer) == (True, "umlaut", None)


@pytest.mark.parametrize("drill, gold, answer", [
    ("en_to_de", "die Tür", "die Tur"),                 # missing umlaut
    ("en_to_de", "schön", "schon"),                     # different word
    ("en_to_de", "die Mutter", "die Mütter"),           # extra umlaut (plural)
    ("en_to_de", "der Schlüssel", "der Schlussel"),
    ("cloze", "Ich hätte gern", "Ich hatte gern"),
    ("cloze", "Er fährt", "Er fahrt"),
])
def test_missing_or_wrong_umlaut_is_a_flagged_mistake(drill, gold, answer):
    assert grade(drill, gold, answer) == (False, "umlaut", None)


def test_umlaut_slip_inside_a_typo_counts_as_umlaut_mistake():
    # One edit away, but the edit drops the umlaut dots → not a typo.
    assert grade("en_to_de", "das Gemüse", "das Gemuse") == (False, "umlaut", None)
    assert grade("en_to_de", "der Kühlschrank", "der Kuhlschrank") == (False, "umlaut", None)


# ── Small typos ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("drill, gold, answer", [
    ("en_to_de", "das Wochenende", "das Wchenende"),        # missing letter
    ("en_to_de", "die Katze", "die Kaztze"),                # extra letter
    ("en_to_de", "der Schlüssel", "der Schlüsel"),          # missing letter, umlaut fine
    ("en_to_de", "der Kühlschrank", "der Kühlshcrank"),     # swapped letters
    ("en_to_de", "die Geschwindigkeit", "die Gechwindikeit"),   # two slips, long word
    ("cloze", "den Kühlschrank", "den Kühslchrank"),
])
def test_small_typos_are_accepted_and_flagged(drill, gold, answer):
    assert grade(drill, gold, answer) == (True, "typo", None)


@pytest.mark.parametrize("drill, gold, answer", [
    ("en_to_de", "der Hund", "den Hund"),         # article: short words must be exact
    ("en_to_de", "der Hund", "der Hnud"),         # 4-letter word: exact
    ("en_to_de", "die Katze", "die Katzen"),      # ending changed (plural)
    ("cloze", "stehe auf", "steht auf"),          # ending changed (person)
    ("cloze", "spielt", "spielst"),               # ending changed
    ("en_to_de", "die Wohnung", "die Whnnung"),   # two slips in a 7-letter word
    ("en_to_de", "Bescheid sagen", "Bescheid"),   # missing word
    ("article", "die", "dei"),                    # article drills stay strict
])
def test_real_mistakes_are_not_typos(drill, gold, answer):
    ok, tags, _ = grade(drill, gold, answer)
    assert ok is False and tags in ("", "article")


def test_typo_tolerance_is_for_typed_drills_only():
    # mcq answers are graded by the caller; unknown drill types stay strict.
    assert grade("other", "das Wochenende", "das Wchenende") == (False, "", None)


def test_long_answers_keep_fuzzy_grading():
    gold = "Ich habe keine Lust, heute ins Kino zu gehen."
    ok, tags, ratio = grade("en_to_de", gold, "Ich habe keine Lust heute ins Kino zu gehen")
    assert ok is True and tags == "" and ratio >= 0.92
    ok, tags, ratio = grade("en_to_de", gold, "Ich habe keine Zeit, morgen ins Kino zu gehen.")
    assert ok is False and tags == "near_miss"


def test_edit_distance_counts_a_swap_as_one():
    assert _edit_distance("hund", "hund") == 0
    assert _edit_distance("hund", "hnud") == 1
    assert _edit_distance("hund", "hun") == 1
    assert _edit_distance("katze", "kaztze") == 1
    assert _edit_distance("", "abc") == 3


# ── Feedback note ──────────────────────────────────────────────────────────

def test_feedback_note():
    assert feedback_note(True, "", "der Hund") is None
    assert feedback_note(False, "", "der Hund") is None
    assert feedback_note(False, "mcq", "der Hund") is None
    assert "typo" in feedback_note(True, "typo", "das Wochenende")
    assert feedback_note(True, "typo", "das Wochenende").endswith("das Wochenende")
    assert feedback_note(True, "umlaut", "die Tür").startswith("Accepted")
    assert feedback_note(False, "umlaut", "die Tür") == "Watch the umlauts and ß: die Tür"
