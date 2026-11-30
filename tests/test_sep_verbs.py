"""Tests for the separable-verb drill (issue #38). Temporary DBs only."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, drills, goals, grade, sep_verbs, sessions, srs, storage, xp


def _item(de, en, notes, sentence, cloze, en_sentence="", id_=1):
    return {"id": id_, "de": de, "de_mit_artikel": de, "en": en, "notes": notes,
            "examples": [{"de": sentence, "en": en_sentence, "cloze": cloze}]}


AUFSTEHEN = _item("aufstehen", "to get up", "Verb, trennbar (auf-) · A1",
                  "Am Wochenende stehe ich erst um zehn Uhr auf.", "stehe … auf",
                  "At the weekend I don't get up until ten.")
VERTRAGEN = _item("vertragen", "to tolerate", "Verb, untrennbar (ver-) · A2",
                  "Ich vertrage keine Milch.", "vertrage", "I can't tolerate milk.")


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def _g(gold, answer):
    ok, tags, _ = grade.grade("sep_verb", gold, answer)
    return ok, tags


@pytest.mark.parametrize("answer", [
    "stehe auf", "auf stehe", "stehe … auf", "stehe ... auf", "auf … stehe", "stehe, auf",
    "stehe / auf", "Stehe Auf", "  stehe    auf  ", "stehe auf-",
])
def test_separable_either_order_and_separators(answer):
    assert _g("stehe … auf", answer) == (True, "")


@pytest.mark.parametrize("answer", ["aufstehe", "steheauf", "aufstehen"])
def test_separable_typed_in_one_piece_is_word_order(answer):
    ok, tags = _g("stehe … auf", answer)
    assert not ok and tags == "word_order"
    note = grade.feedback_note(ok, tags, "stehe … auf")
    assert "separable prefix" in note and "position 2" in note and "end of the clause" in note


def test_wrong_prefix():
    ok, tags = _g("stehe … auf", "stehe an")
    assert not ok and tags == "prefix"
    assert "the prefix here is auf-" in grade.feedback_note(ok, tags, "stehe … auf")
    assert _g("stehe … auf", "an stehe") == (False, "prefix")
    assert _g("stehe … auf", "anstehe") == (False, "word_order prefix")


def test_missing_prefix_and_wrong_form():
    assert _g("stehe … auf", "stehe") == (False, "prefix_missing")
    assert _g("stehe … auf", "stehst auf") == (False, "verb_form")
    assert _g("stehe … auf", "auf") == (False, "verb_form")
    note = grade.feedback_note(False, "verb_form", "stehe … auf")
    assert note == "The prefix is right; the verb form here is stehe."


def test_unrelated_and_empty_answers_get_no_rule_note():
    for answer in ("", "   ", "gehe weg", "stehe ich auf"):
        ok, tags = _g("stehe … auf", answer)
        assert not ok and tags == ""
        assert grade.feedback_note(ok, tags, "stehe … auf") is None


def test_inseparable():
    assert _g("vertrage", "vertrage") == (True, "")
    assert _g("Verstehst", "verstehst") == (True, "")          # case
    for split in ("trage ver", "ver trage", "ver … trage"):
        assert _g("vertrage", split) == (False, "word_order")
    note = grade.feedback_note(False, "word_order", "vertrage")
    assert "inseparable prefix" in note and "never splits off" in note
    assert _g("vertrage", "vertrage auf") == (False, "word_order")  # nothing in the last gap
    assert _g("vertrage", "trage") == (False, "prefix_missing")
    assert _g("vertrage", "betrage") == (False, "prefix")
    assert _g("vergeht", "geht ver") == (False, "word_order")       # short stem


def test_two_way_prefix_notes():
    assert _g("übernimmt", "nimmt über") == (False, "word_order")
    assert "stays attached" in grade.feedback_note(False, "word_order", "übernimmt")
    assert _g("bringt … um", "umbringt") == (False, "word_order")
    assert "in this verb it splits off" in grade.feedback_note(False, "word_order", "bringt … um")


def test_umlauts_and_typos():
    assert _g("fährt … ab", "faehrt ab") == (True, "umlaut")
    assert _g("fährt … ab", "fahrt ab") == (False, "umlaut")
    assert _g("übernimmt", "uebernimmt") == (True, "umlaut")
    assert _g("übernimmt", "ubernimmt") == (False, "umlaut")
    assert _g("schlage … vor", "schalge vor") == (True, "typo")     # one slip in a long word
    assert _g("stellt … ein", "stelle ein")[0] is False              # endings must match
    assert grade.feedback_note(True, "typo", "schlage … vor") == \
        "Accepted with a small typo. Spelling: schlage … vor"


def test_notes_are_kind():
    for tags, gold in [("word_order", "stehe … auf"), ("prefix", "stehe … auf"),
                       ("prefix_missing", "stehe … auf"), ("verb_form", "stehe … auf"),
                       ("word_order", "vertrage"), ("prefix", "vertrage"),
                       ("prefix_missing", "vertrage")]:
        note = grade.feedback_note(False, tags, gold)
        assert note and not any(w in note.lower() for w in ("wrong", "fail", "mistake", "bad"))


# ---------------------------------------------------------------------------
# Finding sentences
# ---------------------------------------------------------------------------

def test_word_tree_split_verb():
    f = sep_verbs.frame(AUFSTEHEN)
    assert (f.finite, f.prefix, f.gold) == ("stehe", "auf", "stehe … auf")
    assert f.prompt == ("Am Wochenende ____ ich erst um zehn Uhr ____.\n"
                        "  (to get up — At the weekend I don't get up until ten.)")


def test_inseparable_gets_the_same_two_gaps():
    f = sep_verbs.frame(VERTRAGEN)
    assert (f.finite, f.prefix, f.gold) == ("vertrage", None, "vertrage")
    assert f.prompt.split("\n")[0] == "Ich ____ keine Milch ____."
    q = _item("verstehen", "to understand", "Verb, untrennbar (ver-)",
              "Verstehst du dich gut mit deinen Kollegen?", "Verstehst")
    assert sep_verbs.frame(q).prompt.split("\n")[0] == "____ du dich gut mit deinen Kollegen ____?"


def test_end_gap_skips_ordinal_dot():
    it = _item("beziehen", "to refer to", "Verb, untrennbar (be-)",
               "Ich beziehe mich auf Ihre E-Mail vom 3. März.", "beziehe")
    assert sep_verbs.frame(it).prompt.split("\n")[0] == "Ich ____ mich auf Ihre E-Mail vom 3. März ____."


@pytest.mark.parametrize("sentence,cloze", [
    ("Sie hat die Prüfung bestanden.", "bestanden"),                 # participle at the end
    ("Ich konnte dem Kuchen nicht widerstehen.", "widerstehen"),      # infinitive at the end
    ("Ich muss gestehen, dass ich das Buch nie gelesen habe.", "gestehen"),
    ("Die alte Heizung muss ersetzt werden.", "ersetzt"),             # after a modal
    ("Es ist schwer zu verstehen und zu lernen.", "verstehen"),       # zu-infinitive
])
def test_non_finite_inseparable_forms_are_left_to_cloze(sentence, cloze):
    assert sep_verbs.frame(_item("x", "x", "Verb, untrennbar (ver-)", sentence, cloze)) is None


def test_unsplit_separable_is_left_to_cloze():
    it = _item("abhalten", "to keep from", "Verb, trennbar (ab-)",
               "Lass dich nicht von deinen Zweifeln abhalten!", "abhalten")
    assert sep_verbs.frame(it) is None


def test_derived_split_for_other_verbs():
    # Enriched (#39) verb: the cloze marks only "hält", the prefix stands at the clause end.
    it = _item("anhalten", "to last", "Verb", "Das schlechte Wetter hält noch bis Freitag an.", "hält")
    f = sep_verbs.frame(it)
    assert f.gold == "hält … an"
    assert f.prompt.startswith("Das schlechte Wetter ____ noch bis Freitag ____.")
    other = _item("überprüfen", "to check", "Verb", "Bitte überprüfe deine Antwort noch einmal.",
                  "überprüfe")
    assert sep_verbs.frame(other).gold == "überprüfe"


@pytest.mark.parametrize("de,notes,sentence,cloze", [
    ("geben", "Verb", "Er gibt mir das Buch.", "gibt"),               # ge- is not a prefix here
    ("bellen", "Verb", "Der Hund bellt die ganze Nacht.", "bellt"),
    ("rutschen", "Verb", "Das Kind rutscht auf dem Eis aus.", "rutscht"),  # lemma has no prefix
    ("der Aufzug", "Substantiv", "Der Aufzug fährt nach oben.", "Der Aufzug"),
])
def test_not_a_prefixed_verb(de, notes, sentence, cloze):
    assert sep_verbs.frame(_item(de, "x", notes, sentence, cloze)) is None


# ---------------------------------------------------------------------------
# Drill selection
# ---------------------------------------------------------------------------

def _pool():
    nouns = [{"id": 100 + i, "de": w, "de_mit_artikel": f"der {w}", "en": w.lower(),
              "notes": "Substantiv", "examples": []}
             for i, w in enumerate("Hund Baum Tisch Stuhl Wagen Zug Berg Weg Hut".split())]
    return [AUFSTEHEN, VERTRAGEN] + nouns


def test_sep_verb_replaces_cloze_and_keeps_the_draw():
    pool = _pool()
    no_sep = set(drills.DRILL_TYPES) - {"sep_verb"}
    for seed in range(50):
        with_sep = [drills.pick_drill_with_pool(it, pool, random.Random(seed)) for it in pool]
        without = [drills.pick_drill_with_pool(it, pool, random.Random(seed), no_sep) for it in pool]
        for a, b in zip(with_sep, without):
            # Same slot in the draw: cloze there becomes sep_verb here, all else equal.
            assert a[0] == ("sep_verb" if b[0] == "cloze" else b[0])
        assert all(d[0] != "cloze" for d in with_sep[:2])


def test_seeded_drill_choice_is_reproducible():
    pool = _pool()
    a = [drills.pick_drill_with_pool(it, pool, random.Random(7)) for it in pool]
    b = [drills.pick_drill_with_pool(it, pool, random.Random(7)) for it in pool]
    assert a == b


def test_modes():
    pool = _pool()
    rng = random.Random(0)
    assert drills.pick_drill_with_pool(AUFSTEHEN, pool, rng, drills.MODE_ALLOWED_TYPES["cloze"])[0] \
        == "sep_verb"
    assert drills.pick_drill_with_pool(AUFSTEHEN, pool, rng, {"cloze"})[0] == "cloze"
    assert drills.pick_drill_with_pool(AUFSTEHEN, pool, rng, {"en_to_de"})[0] == "en_to_de"
    assert "sep_verb" in drills.DRILL_TYPES


def test_gold_answer():
    assert drills.gold_answer(AUFSTEHEN, "sep_verb") == "stehe … auf"
    assert drills.gold_answer(VERTRAGEN, "sep_verb") == "vertrage"
    assert drills.gold_answer(_pool()[3], "sep_verb") is None


def test_xp_bonus_like_cloze():
    assert xp.attempt_xp("sep_verb", True) == xp.attempt_xp("cloze", True) == 15
    assert xp.has_bonus("sep_verb")
    assert xp.attempt_xp("sep_verb", False, "word_order") == 0


# ---------------------------------------------------------------------------
# API: queue, answer, schedule, XP, goal, session
# ---------------------------------------------------------------------------

@pytest.fixture
def db(tmp_path):
    path = tmp_path / "sep.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) VALUES "
                "(1, 'aufstehen', 'aufstehen', 'to get up', 'Verb, trennbar (auf-) · A1', 'word_trees')")
    storage.insert_example(con, vocab_id=1, de_sentence="Am Wochenende stehe ich erst um zehn Uhr auf.",
                           en_sentence="At the weekend I don't get up until ten.",
                           cloze="stehe … auf", style_tag="word_trees")
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) VALUES "
                "(2, 'vertragen', 'vertragen', 'to tolerate', 'Verb, untrennbar (ver-) · A2', 'word_trees')")
    storage.insert_example(con, vocab_id=2, de_sentence="Ich vertrage keine Milch.",
                           en_sentence="I can't tolerate milk.", cloze="vertrage",
                           style_tag="word_trees")
    con.commit()
    con.close()
    return path


def test_api_queue_answer_and_schedule(db):
    with TestClient(api.create_app(db)) as c:
        q = c.get("/queue", params={"mode": "cloze", "seed": 1}).json()
        items = {it["vocab_id"]: it for it in q["items"]}
        assert items[1]["drill_type"] == items[2]["drill_type"] == "sep_verb"
        assert items[1]["prompt"].startswith("Am Wochenende ____ ich erst um zehn Uhr ____.")
        assert "stehe" not in items[1]["prompt"]

        ok = c.post("/answers", json={"vocab_id": 1, "drill_type": "sep_verb",
                                      "prompt": items[1]["prompt"], "answer": "auf stehe",
                                      "session_id": "s1"}).json()
        assert ok["correct"] is True and ok["expected"] == "stehe … auf" and ok["note"] is None
        assert ok["xp"]["earned"] == 15 and ok["xp"]["bonus"] is True
        assert ok["review"]["box"] == 1
        assert ok["example"] == {"de": "Am Wochenende stehe ich erst um zehn Uhr auf.",
                                 "en": "At the weekend I don't get up until ten."}

        no = c.post("/answers", json={"vocab_id": 2, "drill_type": "sep_verb",
                                      "prompt": items[2]["prompt"], "answer": "trage ver",
                                      "session_id": "s1"}).json()
        assert no["correct"] is False and no["error_tags"] == "word_order"
        assert "never splits off" in no["note"]
        assert no["review"]["box"] == 0 and no["xp"]["earned"] == 0
        assert no["goal"]["done"] == 2

    con = storage.connect(db)
    try:
        rows = con.execute("SELECT vocab_id, drill_type, user_answer, is_correct, error_tags, xp, "
                           "session_id FROM attempts ORDER BY id").fetchall()
        assert [tuple(r) for r in rows] == [
            (1, "sep_verb", "auf stehe", 1, "", 15, "s1"),
            (2, "sep_verb", "trage ver", 0, "word_order", 0, "s1"),
        ]
        assert srs.get_state(con, 1).box == 1 and srs.get_state(con, 2).box == 0
        assert goals.status(con).done == 2
        assert sessions.session_stats(con, "s1").attempts == 2
    finally:
        con.close()
