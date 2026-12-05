"""Tests for the AI tutor (issue #45) and contrast cards: picking the words in
play, prompt building, parsing the model's reply (including malformed JSON),
collecting and saving corrections (duplicates), the contrast drill's grading
and attempts, and the /tutor API.  Temporary DBs only; the LLM is always mocked."""

from __future__ import annotations

import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, contrast, daily, drills, grade, srs, storage, tutor, xp

# (id, de, de_mit_artikel, en, notes, word_type, source)
ITEMS = [
    (1, "Termin", "der Termin", "appointment", "Substantiv", "noun", "pipeline:t"),
    (2, "aufstehen", "aufstehen", "to get up", "Verb, trennbar", "verb", "word_trees"),
    (3, "verstehen", "verstehen", "to understand", "Verb", "verb", "word_trees"),
    (4, "schnell", "schnell", "fast", "Adjektiv", "adjective", "pipeline:t"),
    (5, "Bescheid sagen", "Bescheid sagen", "to let someone know", "Ausdruck", "phrase", "pipeline:t"),
    (6, "Küche", "die Küche", "kitchen", "Substantiv", "noun", "pipeline:t"),
    (7, "Wohnung", "die Wohnung", "flat", "Substantiv", "noun", "pipeline:t"),
    (8, "Ich hätte gern einen Kaffee, bitte.", "Ich hätte gern einen Kaffee, bitte.",
     "I'd like a coffee, please.", "Satz", "phrase", "pipeline:t"),          # a sentence: never a target
    (9, "Fahrrad", "das Fahrrad", "bicycle", "Substantiv", "noun", "pipeline:t"),
    (10, "Ich würde warten.", "würde … warten", "I would wait.", "Konjunktiv II", "grammar",
     "explainer:konjunktiv-ii"),                                              # exercise: never a target
    (11, "Regen", "der Regen", "rain", "Substantiv", "noun", "pipeline:t"),    # known (box 4)
]


def _make_db(path: Path) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for row in ITEMS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, word_type, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", row)
    today = srs.today()

    def state(vid, box, due_in):
        srs.save_state(con, srs.ReviewState(vocab_id=vid, box=box, due_date=today + timedelta(days=due_in),
                                            introduced_on=today - timedelta(days=20)))

    state(1, 1, -2)        # due (overdue)
    state(2, 0, 0)         # due today
    state(3, 2, 5)         # learning, weak (wrong answers below)
    state(4, 2, 4)         # learning
    state(5, 1, 3)         # learning phrase
    state(8, 0, -1)        # due, but a sentence
    state(11, 4, 20)       # known
    ts = (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0).isoformat()
    for ok in (0, 0, 1):
        con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, ts) "
                    "VALUES (3, 'en_to_de', 'p', 'a', ?, ?)", (ok, ts))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "t.db")


@pytest.fixture
def con(db):
    c = storage.connect(db)
    yield c
    c.close()


def T(vid, de="x", en="y", reason="due"):
    return tutor.Target(vid, de, en, reason)


def _reply(reply="Super! Und wann stehst du morgen auf?", corrections=(), reply_en="Great!"):
    return json.dumps({"reply": reply, "reply_en": reply_en, "corrections": list(corrections)})


GEHEN = {"wrong": "habe", "right": "bin", "sentence": "Ich bin gestern nach Hause gegangen.",
         "sentence_en": "I went home yesterday.", "note": "gehen forms its Perfekt with sein."}


# ---------------------------------------------------------------------------
# Contrast cards
# ---------------------------------------------------------------------------

def test_parse_notes_chat_import_and_tutor_formats():
    assert contrast.parse_notes("instead of: besitzen") == ("besitzen", "")
    assert contrast.parse_notes("Verb · instead of: besitzen") == ("besitzen", "Verb")
    assert contrast.parse_notes("gehen takes sein. · instead of: habe") == ("habe", "gehen takes sein.")
    assert contrast.parse_notes("instead of: “habe” · Perfekt with sein") == ("habe", "Perfekt with sein")
    assert contrast.parse_notes("Substantiv, maskulin") == ("", "Substantiv, maskulin")
    assert contrast.parse_notes(None) == ("", "")
    assert contrast.parse_notes(contrast.format_notes("habe", "Why.")) == ("habe", "Why.")
    assert contrast.format_notes("habe") == "instead of: habe"


def _card(**kw):
    item = {"id": 50, "de": "bin", "de_mit_artikel": "bin", "en": "I went home yesterday.",
            "notes": "gehen forms its Perfekt with sein. · instead of: habe", "word_type": "correction",
            "source": "pipeline:tutor",
            "examples": [{"de": "Ich bin gestern nach Hause gegangen.", "en": "I went home yesterday.",
                          "cloze": "bin"}]}
    item.update(kw)
    return item


def test_is_contrast_item_needs_word_type_and_marker():
    assert contrast.is_contrast_item(_card())
    assert not contrast.is_contrast_item(_card(word_type="phrase"))
    assert not contrast.is_contrast_item(_card(word_type=None))
    assert not contrast.is_contrast_item(_card(notes="just a note"))
    assert not contrast.is_contrast_item({"de": "bin", "notes": "instead of: habe"})   # no word_type


def test_contrast_drill_shows_gap_in_context_and_the_learners_form():
    drill = contrast.make_drill(_card())
    assert drill[0] == "contrast" and drill[2] == "bin" and drill[3] is None
    assert drill[1] == "Ich ____ gestern nach Hause gegangen.\n  (instead of “habe” — I went home yesterday.)"
    # Without a context sentence (e.g. a Chat Import correction, #41).
    bare = contrast.make_drill(_card(examples=[], en="to have", de="haben", notes="instead of: besitzen"))
    assert bare[1] == "Instead of “besitzen”: ____\n  (to have)"
    assert bare[2] == "haben"
    assert contrast.make_drill({"de": "Hund", "notes": "Substantiv", "word_type": "noun"}) is None


def test_drills_route_contrast_cards_to_their_own_drill_only():
    rng = random.Random(1)
    item = _card()
    pool = [item] + [{"id": i, "de": f"W{i}", "de_mit_artikel": f"das W{i}", "en": f"w{i}",
                      "notes": "Substantiv"} for i in range(1, 12)]
    for _ in range(5):
        assert drills.pick_drill_with_pool(item, pool, rng)[0] == "contrast"
    assert drills.pick_drill_with_pool(item, pool, rng, {"en_to_de"}) is None
    assert drills.pick_drill_with_pool(item, pool, rng, drills.MODE_ALLOWED_TYPES["cloze"])[0] == "contrast"
    assert drills.pick_plan_drill(item, pool, rng, {"en_to_de"})[0] == "contrast"
    assert drills.pick_drill(item)[0] == "contrast"
    assert drills.gold_answer(item, "contrast") == "bin"
    assert drills.gold_answer(pool[1], "contrast") is None
    # Never offered as an MCQ distractor for another item.
    for _ in range(20):
        d = drills.pick_drill_with_pool(pool[1], pool, rng, {"mcq_en_to_de"})
        assert "bin" not in (d[3] or [])


def test_contrast_grading_and_feedback_explain_every_answer():
    item = _card(de="nach Hause", de_mit_artikel="nach Hause",
                 notes="Direction home is nach Hause. · instead of: zu Hause")
    assert grade.grade("contrast", "nach Hause", "nach hause") == (True, "", None)
    ok, tags, _ = grade.grade("contrast", "gegangen", "gegagnen")
    assert ok and tags == "typo"
    assert grade.grade("contrast", "bin", "habe")[0] is False
    assert grade.feedback_note(False, "", "nach Hause", item=item) == "Direction home is nach Hause."
    assert grade.feedback_note(True, "", "nach Hause", item=item) == "Direction home is nach Hause."
    typo = grade.feedback_note(True, "typo", "nach Hause", item=item)
    assert typo.startswith("Accepted with a small typo") and typo.endswith("Direction home is nach Hause.")
    no_expl = _card(notes="instead of: habe")
    assert grade.feedback_note(False, "", "bin", item=no_expl) == "“bin” rather than “habe”."
    assert xp.attempt_xp("contrast", True, "") == 15


# ---------------------------------------------------------------------------
# Words in play
# ---------------------------------------------------------------------------

def test_pick_targets_due_first_then_weak_then_learning(con):
    got = tutor.pick_targets(con, 5, rng=random.Random(0))
    ids = [t.vocab_id for t in got]
    assert len(got) == 5
    assert set(ids[:2]) == {1, 2} and {t.reason for t in got[:2]} == {"due"}
    assert got[2].vocab_id == 3 and got[2].reason == "weak"
    assert {t.reason for t in got[3:]} == {"learning"} and set(ids[3:]) <= {4, 5}
    assert 8 not in ids and 10 not in ids and 11 not in ids        # sentence, exercise, known
    assert got[0].de in ("der Termin", "aufstehen") and got[0].en


def test_pick_targets_clamps_n_and_skips_contrast_cards(con):
    con.execute("UPDATE vocab_items SET word_type = 'correction', notes = 'instead of: Termine' WHERE id = 4")
    con.commit()
    ids = [t.vocab_id for t in tutor.pick_targets(con, 99, rng=random.Random(0))]
    assert len(ids) <= tutor.TARGETS_RANGE[1] and 4 not in ids
    assert len(tutor.pick_targets(con, 1, rng=random.Random(0))) == tutor.TARGETS_RANGE[0]


def test_pick_targets_empty_db(tmp_path):
    c = storage.connect(tmp_path / "e.db")
    storage.init_db(c)
    assert tutor.pick_targets(c) == []
    c.close()


def test_load_targets_keeps_order_and_drops_unusable_ids(con):
    got = tutor.load_targets(con, [3, 999, 8, 1, 3, 10])
    assert [t.vocab_id for t in got] == [3, 1]
    assert got[1].reason == "due" and got[0].reason == "learning"


# ---------------------------------------------------------------------------
# Which words were used (no LLM)
# ---------------------------------------------------------------------------

def test_used_ids_matches_inflected_split_lowercase_and_phrases(con):
    targets = tutor.load_targets(con, [1, 2, 3, 4, 5, 6])
    assert tutor.used_ids(con, targets, "Ich stehe um sieben Uhr auf.") == [2]
    assert tutor.used_ids(con, targets, "ich habe morgen einen termin") == [1]
    assert tutor.used_ids(con, targets, "Hast du das verstanden? Ich laufe schneller.") == [3, 4]
    assert tutor.used_ids(con, targets, "Kannst du mir Bescheid sagen, bitte?") == [5]
    assert tutor.used_ids(con, targets, "Die Küchen sind groß.") == [6]
    assert tutor.used_ids(con, targets, "Hallo, wie geht's?") == []
    assert tutor.used_ids(con, [], "Termin") == []


def _phrase(vid, de):
    return {"id": vid, "de": de, "de_mit_artikel": de, "en": "x", "notes": "Ausdruck",
            "word_type": "phrase", "plural": None, "box": None, "due_date": None}


@pytest.mark.parametrize("text", [
    "Es ist wichtig, den Rhythmus beizubehalten.",
    "Ich behalte den Rhythmus bei.",
    "Wir haben den Rhythmus beibehalten.",
    "den Rhythmus beibehalten",
    "es ist wichtig, dem rhythmus beizubehalten",      # article and lower case don't matter
    "Behielt er den Rhythmus bei?",
])
def test_used_ids_counts_a_phrase_in_inflected_forms(text):
    items = [_phrase(1, "Den Rhythmus beibehalten")]
    assert tutor.used_ids(items, [T(1)], text) == [1]


@pytest.mark.parametrize("text", [
    "Ich behalte das Buch.",                            # the noun is missing
    "Rhythmus",                                         # the verb is missing
    "Der Rhythmus ist gut.",
])
def test_used_ids_needs_every_content_word_of_a_phrase(text):
    items = [_phrase(1, "Den Rhythmus beibehalten")]
    assert tutor.used_ids(items, [T(1)], text) == []


def test_used_ids_phrase_placeholders_are_not_required():
    items = [_phrase(1, "sich auf etwas freuen"), _phrase(2, "jdm. etwas vorwerfen"),
             _phrase(3, "Bescheid sagen")]
    targets = [T(1), T(2), T(3)]
    assert tutor.used_ids(items, targets, "Ich freue mich auf das Wochenende.") == [1]
    assert tutor.used_ids(items, targets, "Sie wirft ihm vor, dass er zu spät kommt.") == [2]
    assert tutor.used_ids(items, targets, "Er hat mir Faulheit vorgeworfen.") == [2]
    assert tutor.used_ids(items, targets, "Ich sage dir morgen Bescheid.") == [3]
    assert tutor.used_ids(items, targets, "Ich sage nichts.") == []


def test_used_ids_phrase_needs_all_its_words_negation_included():
    items = [_phrase(1, "auf jeden Fall"), _phrase(2, "Glücksspiele spielen"), _phrase(3, "das habe ich")]
    targets = [T(1), T(2), T(3)]
    assert tutor.used_ids(items, targets, "Das mache ich auf jeden Fall!") == [1]
    assert tutor.used_ids(items, targets, "Der Fall ist klar. Auf keinen Fall!") == []
    assert tutor.used_ids(items, targets, "Ich habe nie ein Glücksspiel gespielt.") == [2]
    assert tutor.used_ids(items, targets, "Das habe ich!") == [3]          # function words only: exact match


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

def test_build_messages_lists_words_topic_and_turn_rules():
    targets = [T(1, "der Termin", "appointment"), T(2, "aufstehen", "to get up")]
    first = tutor.build_messages(targets, "Arbeit", [], None, turn=0)
    sys_ = first[0]["content"]
    assert first[0]["role"] == "system" and "- der Termin — appointment" in sys_
    assert "Topic: Arbeit" in sys_ and "[start]" in sys_ and '"corrections" must be []' in sys_
    assert first[-1] == {"role": "user", "content": "[start]"}
    assert "Never say \"wrong\"" in sys_

    history = [tutor.Message("tutor", f"T{i}") if i % 2 == 0 else tutor.Message("learner", f"L{i}")
               for i in range(20)]
    msgs = tutor.build_messages(targets, "", history, "  Ich bin müde. ", turn=3)
    assert len(msgs) == 1 + tutor.HISTORY_WINDOW + 1
    assert msgs[1] == {"role": "assistant", "content": "T8"} and msgs[2]["role"] == "user"
    assert msgs[-1] == {"role": "user", "content": "Ich bin müde."}
    assert "learner message 3 of 8" in msgs[0]["content"] and "everyday life" in msgs[0]["content"]
    last = tutor.build_messages(targets, "", [], "Tschüss", turn=tutor.MAX_TURNS)
    assert "last message" in last[0]["content"] and "say goodbye" in last[0]["content"]


# ---------------------------------------------------------------------------
# Parsing the model's reply
# ---------------------------------------------------------------------------

MSG = "Ich habe gestern nach Hause gegangen und war sehr  Müde."


def test_parse_reply_valid_with_corrections_taken_as_written():
    raw = _reply(corrections=[GEHEN, {"wrong": "müde", "right": "müde", "note": "same"},
                              {"wrong": "war sehr müde", "right": "war sehr, sehr müde", "sentence": "x"}])
    r = tutor.parse_reply(raw, MSG)
    assert r.reply.startswith("Super!") and r.reply_en == "Great!"
    assert [c.wrong for c in r.corrections] == ["habe", "sehr"]
    assert r.corrections[1].right == "sehr, sehr"
    first = r.corrections[0]
    assert (first.right, first.sentence, first.sentence_en) == ("bin", GEHEN["sentence"], GEHEN["sentence_en"])
    assert first.original == "Ich habe gestern nach Hause gegangen und war sehr Müde."
    assert r.corrections[1].sentence == "" and r.corrections[1].sentence_en == ""   # 'x' lacks the right form


def test_narrow_keeps_only_what_changes():
    assert tutor.narrow("Am Wochenende ich habe mit meine Freunde nach Kapstadt gefahren",
                        "Am Wochenende bin ich mit meinen Freunden nach Kapstadt gefahren") == \
        ("ich habe mit meine Freunde", "bin ich mit meinen Freunden")
    assert tutor.narrow("mein Chef", "meinem Chef") == ("mein", "meinem")
    assert tutor.narrow("gehe Hause", "gehe nach Hause") == ("Hause", "nach Hause")
    assert tutor.narrow("Sonntag abend", "Sonntagabend") == ("Sonntag abend", "Sonntagabend")
    assert tutor.narrow("habe", "bin") == ("habe", "bin")


def test_parse_reply_narrows_whole_sentences_and_drops_long_ones():
    msg = "Am Wochenende ich habe mit meine Freunde nach Kapstadt gefahren."
    whole = {"wrong": msg.rstrip("."), "right": "Am Wochenende bin ich mit meinen Freunden nach Kapstadt gefahren",
             "sentence": "Am Wochenende bin ich mit meinen Freunden nach Kapstadt gefahren."}
    c = tutor.parse_reply(_reply(corrections=[whole]), msg).corrections[0]
    assert (c.wrong, c.right) == ("ich habe mit meine Freunde", "bin ich mit meinen Freunden")
    assert c.sentence == whole["sentence"]
    long_msg = "eins zwei drei vier fünf sechs sieben acht"
    long = {"wrong": long_msg, "right": "ein zwo drei vier fünf sechs sieben neun"}
    assert tutor.parse_reply(_reply(corrections=[long]), long_msg).corrections == []


def test_parse_reply_keeps_wider_span_when_short_form_repeats_in_sentence():
    msg = "Der Hund schläft in die Küche."
    raw = {"wrong": "in die Küche", "right": "in der Küche", "sentence": "Der Hund schläft in der Küche."}
    c = tutor.parse_reply(_reply(corrections=[raw]), msg).corrections[0]
    assert (c.wrong, c.right) == ("die", "der")          # "der" appears once (case-sensitive)
    msg2 = "Ich gebe der Frau die Blume in die Küche."
    raw2 = {"wrong": "in die Küche", "right": "in der Küche",
            "sentence": "Ich gebe der Frau die Blume in der Küche."}
    c2 = tutor.parse_reply(_reply(corrections=[raw2]), msg2).corrections[0]
    assert (c2.wrong, c2.right) == ("in die Küche", "in der Küche")
    assert contrast.prompt_for(contrast.Card(c2.wrong, c2.right, "", c2.sentence, "")).startswith(
        "Ich gebe der Frau die Blume ____.")


def test_parse_reply_drops_untraceable_and_caps_corrections():
    many = [{"wrong": w, "right": w + "x"} for w in ("Ich", "habe", "gestern", "nach", "Hause")]
    r = tutor.parse_reply(_reply(corrections=many + [{"wrong": "Katze", "right": "Hund"}, "junk", None]), MSG)
    assert len(r.corrections) == tutor.MAX_CORRECTIONS_PER_TURN
    assert all(c.wrong in MSG for c in r.corrections)
    # The opening has no learner message: corrections are ignored.
    assert tutor.parse_reply(_reply(corrections=[GEHEN]), "").corrections == []
    # Quoted / punctuated wrong part still traced.
    r2 = tutor.parse_reply(_reply(corrections=[{"wrong": "“habe”,", "right": "bin"}]), MSG)
    assert r2.corrections[0].wrong == "habe"


def test_parse_reply_fences_plain_text_and_malformed_json():
    fenced = "```json\n" + _reply(reply="Hallo!") + "\n```"
    assert tutor.parse_reply(fenced, "x").reply == "Hallo!"
    assert tutor.parse_reply("Sure: " + _reply(reply="Na?") + " hope that helps", "x").reply == "Na?"
    plain = tutor.parse_reply("Schön! Was machst du am Wochenende?", "x")
    assert plain.reply == "Schön! Was machst du am Wochenende?" and plain.corrections == []
    for bad in ('{"reply": "Hal', '{"reply": ""}', "", '["a"]', '{"corrections": []}', "{not json}"):
        with pytest.raises(tutor.TutorFailed):
            tutor.parse_reply(bad, "x")
    odd = tutor.parse_reply(json.dumps({"reply": "Ok", "corrections": "none"}), "x")
    assert odd.corrections == [] and odd.reply_en == ""


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------

def test_take_turn_counts_turns_and_reports_used_words(con):
    targets = tutor.load_targets(con, [1, 2])
    calls = []

    def fake(messages):
        calls.append(messages)
        return _reply(corrections=[{"wrong": "habe", "right": "bin", "note": "sein"}])

    history = [tutor.Message("tutor", "Hallo!")]
    res = tutor.take_turn(con, targets, "", history, "Ich habe früh aufgestanden.", complete=fake)
    assert len(calls) == 1 and res.turn == 1 and res.turns_left == tutor.MAX_TURNS - 1 and not res.done
    assert res.used == [2] and res.corrections[0].right == "bin"
    full = [tutor.Message("learner" if i % 2 else "tutor", "x") for i in range(2 * tutor.MAX_TURNS - 1)]
    last = tutor.take_turn(con, targets, "", full, "Tschüss!", complete=fake)
    assert last.turn == tutor.MAX_TURNS and last.done and last.turns_left == 0
    with pytest.raises(ValueError):
        tutor.take_turn(con, targets, "", full + [tutor.Message("learner", "x")], "noch was", complete=fake)
    with pytest.raises(ValueError):
        tutor.take_turn(con, targets, "", [], "   ", complete=fake)
    op = tutor.opening(targets, "Reisen", complete=lambda m: _reply(reply="Hallo! Reist du gern?",
                                                                     corrections=[GEHEN]))
    assert op.reply == "Hallo! Reist du gern?" and op.corrections == [] and op.turn == 0


def test_llm_errors_become_readable_tutor_errors(con):
    targets = tutor.load_targets(con, [1])

    class LLMError(RuntimeError):
        kind = "quota"

    def broke(_):
        raise LLMError("Your OpenAI account has no credit left.")

    with pytest.raises(tutor.TutorFailed) as e:
        tutor.take_turn(con, targets, "", [], "Hallo", complete=broke)
    assert e.value.kind == "quota" and "credit" in str(e.value)

    def missing(_):
        raise ImportError("openai")

    with pytest.raises(tutor.TutorFailed) as e:
        tutor.opening(targets, complete=missing)
    assert e.value.kind == "config"


# ---------------------------------------------------------------------------
# Collecting and saving corrections
# ---------------------------------------------------------------------------

def _corr(**kw):
    base = dict(GEHEN, original="Ich habe gestern nach Hause gegangen.")
    base.update(kw)
    return tutor.Correction(**base)


def test_summarize_dedupes_and_reports_words_used(con):
    targets = tutor.load_targets(con, [1, 2, 3])
    history = [tutor.Message("tutor", "Hast du einen Termin?"), tutor.Message("learner", "Ja, einen Termin."),
               tutor.Message("tutor", "Wann stehst du auf?"), tutor.Message("learner", "Ich stehe um 7 auf.")]
    s = tutor.summarize(con, targets, history, [_corr(), _corr(wrong="Habe", right="bin "), _corr(wrong="a", right="b")])
    assert s.used == [1, 2] and s.unused == [3] and s.learner_turns == 2
    assert [(c.wrong, c.right) for c in s.corrections] == [("habe", "bin"), ("a", "b")]
    assert all(c.saved_id is None for c in s.corrections)
    vid = tutor.save(con, [_corr()])[0].vocab_id
    s2 = tutor.summarize(con, targets, history, [_corr()])
    assert s2.corrections[0].saved_id == vid


def test_save_creates_contrast_card_and_reports_duplicates(con):
    res = tutor.save(con, [_corr(), _corr(wrong="zu Hause", right="nach Hause", note="Direction.",
                                          sentence="Ich gehe nach Hause.", sentence_en="I'm going home.")])
    assert [r.added for r in res] == [True, True]
    row = con.execute("SELECT de, de_mit_artikel, en, notes, word_type, source FROM vocab_items WHERE id = ?",
                      (res[0].vocab_id,)).fetchone()
    assert row == ("bin", "bin", "I went home yesterday.",
                   "gehen forms its Perfekt with sein. · instead of: habe", "correction", "pipeline:tutor")
    ex = con.execute("SELECT de_sentence, en_sentence, style_tag, cloze FROM examples WHERE vocab_id = ?",
                     (res[0].vocab_id,)).fetchall()
    assert ex == [("Ich bin gestern nach Hause gegangen.", "I went home yesterday.", "tutor", "bin")]
    assert srs.get_state(con, res[0].vocab_id) is None                       # a new item
    again = tutor.save(con, [_corr(wrong="HABE"), _corr(wrong="hatte")])
    assert again[0].duplicate and not again[0].added and again[0].vocab_id == res[0].vocab_id
    assert again[1].added                                                      # another wrong form
    n = con.execute("SELECT COUNT(*) FROM vocab_items WHERE word_type = 'correction'").fetchone()[0]
    assert n == 3


def test_save_never_overwrites_an_unrelated_item(con):
    res = tutor.save(con, [tutor.Correction("Termine", "der Termin", "", "", "", "")])
    assert res[0].added
    assert res[0].vocab_id != 1
    assert con.execute("SELECT notes, word_type FROM vocab_items WHERE id = 1").fetchone() == ("Substantiv", "noun")
    en = con.execute("SELECT en FROM vocab_items WHERE id = ?", (res[0].vocab_id,)).fetchone()[0]
    assert en == "instead of “Termine”"


def test_saved_card_comes_back_as_contrast_drill_in_todays_plan(con):
    vid = tutor.save(con, [_corr()])[0].vocab_id
    plan = daily.today_plan(con)
    assert vid in plan.new_ids
    item = next(i for i in daily.plan_items(con, plan) if i["id"] == vid)
    drill = drills.pick_plan_drill(item, [item], random.Random(0))
    assert drill[0] == "contrast" and drill[2] == "bin"
    assert drill[1].startswith("Ich ____ gestern nach Hause gegangen.")
    # The Reader never marks a card's form as a word.
    from german_pipeline import reader
    assert vid not in {it["id"] for it in reader.load_items(con)}


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@pytest.fixture
def client(db):
    with TestClient(api.create_app(db)) as c:
        yield c


@pytest.fixture
def fake_llm(monkeypatch):
    calls = []

    def llm(messages):
        calls.append(messages)
        last = messages[-1]["content"]
        if last == "[start]":
            return _reply(reply="Hallo! Wann stehst du normalerweise auf?", reply_en="Hi! When do you get up?")
        return _reply(reply="Ah, du bist früh aufgestanden!",
                      corrections=[{"wrong": "habe", "right": "bin", "note": "aufstehen takes sein.",
                                    "sentence": "Ich bin früh aufgestanden.", "sentence_en": "I got up early."}])

    monkeypatch.setattr(tutor, "_default_complete", llm)
    return calls


def test_api_full_conversation(client, fake_llm, db):
    r = client.post("/tutor/start", json={"topic": "Alltag", "n": 4})
    assert r.status_code == 200, r.text
    start = r.json()
    assert start["reply"].startswith("Hallo!") and start["max_turns"] == tutor.MAX_TURNS
    ids = [t["vocab_id"] for t in start["targets"]]
    assert len(ids) == 4 and {1, 2} <= set(ids) and "Alltag" in start["topics"]
    assert len(fake_llm) == 1

    history = [{"role": "tutor", "text": start["reply"]}]
    turn = client.post("/tutor/turn", json={"targets": ids, "topic": "Alltag", "history": history,
                                            "message": "Ich habe heute früh aufgestanden."}).json()
    assert turn["turn"] == 1 and turn["used"] == [2] and not turn["done"]
    assert turn["corrections"][0]["wrong"] == "habe" and turn["corrections"][0]["right"] == "bin"
    assert len(fake_llm) == 2 and "learner message 1 of 8" in fake_llm[-1][0]["content"]
    history += [{"role": "learner", "text": "Ich habe heute früh aufgestanden."},
                {"role": "tutor", "text": turn["reply"]}]

    fin = client.post("/tutor/finish", json={"targets": ids, "history": history,
                                             "corrections": turn["corrections"] * 2}).json()
    assert fin["used"] == [2] and 2 not in fin["unused"] and fin["learner_turns"] == 1
    assert len(fin["corrections"]) == 1 and fin["corrections"][0]["saved_id"] is None
    assert len(fake_llm) == 2                                                  # no LLM call

    saved = client.post("/tutor/save", json={"corrections": fin["corrections"]}).json()
    assert saved["added"] == 1 and saved["duplicates"] == 0
    vid = saved["results"][0]["vocab_id"]
    again = client.post("/tutor/save", json={"corrections": fin["corrections"]}).json()
    assert again["added"] == 0 and again["duplicates"] == 1

    cards = client.get(f"/tutor/cards?ids={vid},1").json()
    assert len(cards) == 1 and cards[0]["drill_type"] == "contrast" and cards[0]["box"] is None
    assert cards[0]["prompt"].startswith("Ich ____ früh aufgestanden.") and cards[0]["topic"] == "More natural"
    assert cards[0]["help"] == contrast.INSTRUCTION

    ans = client.post("/answers", json={"vocab_id": vid, "drill_type": "contrast", "prompt": cards[0]["prompt"],
                                        "answer": "bin", "session_id": "tutor-1"}).json()
    assert ans["correct"] and ans["expected"] == "bin" and ans["xp"]["earned"] == 15
    assert ans["note"] == "aufstehen takes sein."
    assert ans["example"] == {"de": "Ich bin früh aufgestanden.", "en": "I got up early."}
    wrong = client.post("/answers", json={"vocab_id": vid, "drill_type": "contrast", "prompt": "p",
                                          "answer": "habe", "session_id": "tutor-1"}).json()
    assert not wrong["correct"] and wrong["note"] == "aufstehen takes sein."
    c = storage.connect(db)
    try:
        rows = c.execute("SELECT drill_type, is_correct, session_id FROM attempts WHERE vocab_id = ?",
                         (vid,)).fetchall()
        assert rows == [("contrast", 1, "tutor-1"), ("contrast", 0, "tutor-1")]
        assert srs.get_state(c, vid) is not None
    finally:
        c.close()


def test_api_saved_card_shows_up_in_the_queue(client, fake_llm):
    corr = {"wrong": "habe", "right": "bin", "note": "sein.", "sentence": "Ich bin da.", "sentence_en": "I'm here."}
    vid = client.post("/tutor/save", json={"corrections": [corr]}).json()["results"][0]["vocab_id"]
    q = client.get("/queue").json()
    card = next(i for i in q["items"] if i["vocab_id"] == vid)
    assert card["drill_type"] == "contrast" and card["topic"] == "More natural" and card["box"] is None


def test_api_turn_limits_and_validation(client, fake_llm):
    full = [{"role": "learner" if i % 2 else "tutor", "text": "x"} for i in range(2 * tutor.MAX_TURNS + 1)]
    r = client.post("/tutor/turn", json={"targets": [1], "history": full, "message": "noch was"})
    assert r.status_code == 409 and "finished" in r.json()["detail"]
    assert client.post("/tutor/turn", json={"targets": [999], "message": "Hallo"}).status_code == 422
    assert client.post("/tutor/turn", json={"targets": [], "message": "Hallo"}).status_code == 422
    assert client.post("/tutor/turn", json={"targets": [1], "message": ""}).status_code == 422
    assert client.post("/tutor/turn", json={"targets": [1], "message": "x" * 501}).status_code == 422
    assert client.post("/tutor/start", json={"n": 9}).status_code == 422
    assert client.post("/tutor/save", json={"corrections": []}).status_code == 422
    assert client.get("/tutor/cards?ids=abc").status_code == 422
    assert client.get("/tutor/cards?ids=1").json() == []


def test_api_llm_errors(client, monkeypatch):
    class LLMError(RuntimeError):
        def __init__(self, msg, kind):
            super().__init__(msg)
            self.kind = kind

    def no_key(_):
        raise LLMError("No OpenAI API key found.", "config")

    monkeypatch.setattr(tutor, "_default_complete", no_key)
    r = client.post("/tutor/start", json={})
    assert r.status_code == 503 and "API key" in r.json()["detail"]
    monkeypatch.setattr(tutor, "_default_complete", lambda m: '{"reply": "Hal')
    r = client.post("/tutor/turn", json={"targets": [1], "message": "Hallo"})
    assert r.status_code == 502 and "garbled" in r.json()["detail"]


def test_api_start_with_nothing_to_practise(tmp_path, fake_llm):
    path = tmp_path / "empty.db"
    c = storage.connect(path)
    storage.init_db(c)
    c.close()
    with TestClient(api.create_app(path)) as cl:
        r = cl.post("/tutor/start", json={})
    assert r.status_code == 409 and fake_llm == []
