"""Tests for the Reader (issue #44): tokenising, matching, status, lookup,
duplicate detection, save, and the /reader API.  Temporary DBs only; the LLM
is always mocked."""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, reader, srs, storage

# (id, de, de_mit_artikel, en, notes, word_type, plural, source)
ITEMS = [
    (1, "Hund", "der Hund", "dog", "Substantiv, maskulin", "noun", "die Hunde", "pipeline:t"),
    (2, "aufstehen", "aufstehen", "to get up", "Verb, trennbar (auf-) · Perfekt: ist aufgestanden · A1",
     "verb", None, "word_trees"),
    (3, "verstehen", "verstehen", "to understand", "Verb, untrennbar (ver-) · Perfekt: hat verstanden",
     "verb", None, "word_trees"),
    (4, "schnell", "schnell", "fast", "Adjektiv", "adjective", None, "pipeline:t"),
    (5, "Essen", "das Essen", "food", "Substantiv, neutral", "noun", "die Essen", "pipeline:t"),
    (6, "essen", "essen", "to eat", "Verb", "verb", None, "pipeline:t"),
    (7, "Tür", "die Tür", "door", "Substantiv", "noun", "die Türen", "pipeline:t"),
    (8, "spielen", "spielen", "to play", "Verb", "verb", None, "pipeline:t"),
    (9, "Vorsicht, du Trottel", "Vorsicht, du Trottel", "watch out, you idiot", "", "phrase", None,
     "pipeline:t"),
    (10, "Wie kommen Sie auf diese Idee?", "Wie kommen Sie auf diese Idee?", "How did you get that idea?",
     "", "sentence", None, "pipeline:t"),
    (11, "geklaut/ gestohlen", "geklaut/ gestohlen", "stolen", "Adjective, Participle", "adjective", None,
     "pipeline:t"),
    (12, "anrufen", "anrufen", "to call", "Verb", "verb", None, "pipeline:t"),
]


def _make_db(path: Path) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for row in ITEMS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, word_type, plural, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
    # A grammar exercise row (issue #42) is not a word.
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source) "
                "VALUES (50, 'Tür', 'Tür', 'x', 'explainer:konjunktiv-ii')")
    today = srs.today()
    # Hund: known (box 3); aufstehen: learning (box 1); the rest have no state.
    srs.save_state(con, srs.ReviewState(vocab_id=1, box=3, due_date=today + timedelta(days=7),
                                        introduced_on=today - timedelta(days=20)))
    srs.save_state(con, srs.ReviewState(vocab_id=2, box=1, due_date=today,
                                        introduced_on=today - timedelta(days=3)))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "reader.db")


@pytest.fixture
def con(db):
    c = storage.connect(db)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _fresh_cache():
    reader.clear_cache()
    yield
    reader.clear_cache()


class FakeLLM:
    """Records calls; answers with a fixed lookup per word."""

    def __init__(self, answers: dict[str, dict] | None = None):
        self.calls: list[tuple[str, str]] = []
        self.answers = answers or {}

    def __call__(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        word = user.split("\n")[0].removeprefix("Word: ").strip()
        return json.dumps(self.answers.get(word.lower(), {
            "lemma": word, "deutsch_mit_artikel": word, "word_type": "adverb", "plural": None,
            "englisch": f"<{word}>", "afrikaans": "", "hinweise": "Adverb", "form": "",
            "sentence_en": "Translated sentence.",
        }))


KATZEN = {"lemma": "Katze", "deutsch_mit_artikel": "die Katze", "word_type": "noun",
          "plural": "die Katzen", "englisch": "cat", "afrikaans": "kat",
          "hinweise": "Substantiv, feminin", "form": "plural", "sentence_en": "The cats sleep."}


def _lex(*rows):
    items = [dict(zip(("id", "de", "de_mit_artikel", "en", "notes", "word_type", "plural", "source"), r))
             for r in rows]
    return reader.build_lexicon(items)


def _marks(text: str, lex) -> list[tuple[str, str, object]]:
    tokens, _ = reader.tokenize(text)
    reader.analyse_tokens(tokens, lex)
    return [(t.text, t.status, t.vocab_id) for t in tokens if t.kind == "word"]


# ---------------------------------------------------------------------------
# Tokenising
# ---------------------------------------------------------------------------

def test_tokenize_keeps_every_character_and_finds_sentences():
    text = "Am 3. März stehe ich z. B. früh auf. Dann geht's los!\nNeue Zeile... und weiter."
    tokens, sentences = reader.tokenize(text)
    assert "".join(t.text for t in tokens) == text
    assert sentences == ["Am 3. März stehe ich z. B. früh auf.", "Dann geht's los!",
                         "Neue Zeile... und weiter."]
    words = [t.text for t in tokens if t.kind == "word"]
    assert "geht's" in words and "z" in words
    assert [t.kind for t in tokens if t.text == "3"] == ["number"]


def test_tokenize_quotes_and_sentence_starts():
    tokens, sentences = reader.tokenize('Er sagte: „Das ist gut.“ Danach ging er.')
    assert sentences == ["Er sagte: „Das ist gut.“", "Danach ging er."]
    start = {t.text: t.start for t in tokens if t.kind == "word"}
    assert start["Er"] and start["Das"] and start["Danach"]
    assert not start["sagte"] and not start["ist"]


def test_tokenize_paragraph_breaks_end_sentences_and_empty_text():
    tokens, sentences = reader.tokenize("Überschrift\n\nDer Text beginnt hier")
    assert sentences == ["Überschrift", "Der Text beginnt hier"]
    assert [t.kind for t in tokens].count("break") == 1
    assert reader.tokenize("") == ([], [])


def test_norm_keeps_umlauts_and_sz():
    assert reader.norm("Schön") == "schön" != reader.norm("schon")
    assert reader.norm("Straße") == "straße"
    assert reader.norm("geht’s") == "geht"


# ---------------------------------------------------------------------------
# Inflection rules
# ---------------------------------------------------------------------------

def test_verb_forms_regular_strong_and_prefixed():
    assert {"spiele", "spielst", "spielt", "spielte", "gespielt", "gespielten"} <= reader.verb_forms("spielen").forms
    auf = reader.verb_forms("aufstehen")
    assert {"aufsteht", "aufstand", "aufgestanden", "aufzustehen"} <= auf.forms
    assert auf.prefix == "auf" and {"stehe", "steht", "stand", "standen"} <= auf.finite
    ver = reader.verb_forms("verstehen")
    assert {"verstehe", "verstand", "verstanden"} <= ver.forms and ver.prefix is None
    assert reader.verb_forms("veranstalten").participle == "veranstaltet"
    assert reader.verb_forms("beantworten").participle == "beantwortet"
    assert reader.verb_forms("kritisieren").participle == "kritisiert"
    assert reader.verb_forms("arbeiten").participle == "gearbeitet"
    # A separable verb on an inseparable base splits too (issue #92).
    bei = reader.verb_forms("beibehalten")
    assert {"beibehalten", "beizubehalten", "beibehält"} <= bei.forms
    assert bei.prefix == "bei" and {"behalte", "behält", "behielt"} <= bei.finite
    assert {"sammle", "sammelt"} <= reader.verb_forms("sammeln").forms
    an = reader.verb_forms("anfangen")
    assert {"anfängt", "anfing", "angefangen"} <= an.forms and {"fängt", "fing"} <= an.finite


def test_strong_verb_table_is_clean():
    names = [line.split()[0] for line in reader.STRONG_VERBS_TABLE.strip().splitlines()]
    assert len(names) == len(set(names)), "a verb is listed twice"
    assert all(len(line.split()) == 4 for line in reader.STRONG_VERBS_TABLE.strip().splitlines())
    assert reader.ALSO_WEAK <= set(reader.STRONG_VERBS)
    assert reader._OWN_PREFIX <= set(reader.STRONG_VERBS)


@pytest.mark.parametrize("inf, forms", [
    ("blasen", {"bläst", "blies", "geblasen"}),
    ("aufblasen", {"aufgeblasen", "aufblies"}),
    ("verbergen", {"verbirgt", "verbarg", "verborgen"}),
    ("verschwinden", {"verschwand", "verschwunden"}),
    ("beschließen", {"beschloss", "beschlossen"}),
    ("schmelzen", {"schmilzt", "schmolz", "geschmolzen"}),
    ("schwören", {"schwor", "geschworen"}),
    ("gebären", {"gebar", "geboren"}),
    ("verderben", {"verdirbt", "verdarb", "verdorben"}),
])
def test_more_strong_verbs(inf, forms):
    vf = reader.verb_forms(inf)
    assert forms <= (vf.forms | vf.finite)


def test_verbs_with_strong_and_weak_forms_match_both():
    schaffen = reader.verb_forms("schaffen").forms
    assert {"schuf", "geschaffen", "schaffte", "geschafft"} <= schaffen
    erschrecken = reader.verb_forms("erschrecken").forms
    assert {"erschrak", "erschrocken", "erschreckte", "erschreckt"} <= erschrecken
    assert "geerschreckt" not in erschrecken
    assert {"angeschafft", "angeschaffte"} <= reader.verb_forms("anschaffen").forms
    assert {"gewogen", "gewiegt"} <= reader.verb_forms("wiegen").forms
    lex = _lex((30, "schaffen", "schaffen", "to manage", "Verb", "verb", None, "pipeline:t"))
    marks = dict((w, v) for w, _s, v in _marks("Wir haben es geschafft. Gott schuf die Welt.", lex))
    assert marks["geschafft"] == 30 and marks["schuf"] == 30


def test_noun_and_adjective_forms():
    assert {"hund", "hunde", "hunden", "hundes"} <= reader.noun_forms("Hund", "die Hunde")
    assert {"lehrerin", "lehrerinnen"} <= reader.noun_forms("Lehrerin")
    assert {"schnelle", "schneller", "schnellsten"} <= reader.adjective_forms("schnell")
    assert {"dunkle", "dunkler"} <= reader.adjective_forms("dunkel")


def test_headwords_from_messy_entries():
    assert reader.headwords({"de": "Die Autobahn, die Autobahnen (PL)",
                             "de_mit_artikel": "die Autobahn, die Autobahnen (PL)",
                             "word_type": "noun"}) == ["Autobahn", "Autobahnen"]
    assert reader.headwords({"de": "Sich zu etwas aufraffen", "word_type": "verb"}) == ["aufraffen"]
    assert reader.headwords({"de": "Bieder = konservativ", "word_type": "adjective"}) == ["Bieder"]
    assert reader.headwords({"de": "Vorsicht, du Trottel", "word_type": "phrase"}) == []
    assert reader.headwords({"de": "Wie geht's?", "word_type": "sentence"}) == []


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def test_inflected_forms_match_their_item():
    lex = _lex(*ITEMS)
    marks = dict((w, vid) for w, _st, vid in _marks(
        "Die Hunde spielten schnell. Er hat es verstanden, sie spielt mit schnellen Hunden.", lex))
    assert marks["Hunde"] == 1 and marks["Hunden"] == 1
    assert marks["spielten"] == 8 and marks["spielt"] == 8
    assert marks["verstanden"] == 3
    assert marks["schnell"] == 4 and marks["schnellen"] == 4


def test_separable_verb_split_over_the_clause_is_one_word():
    lex = _lex(*ITEMS)
    tokens, _ = reader.tokenize("Am Wochenende stehe ich erst um zehn auf, aber dann rufe ich dich an.")
    reader.analyse_tokens(tokens, lex)
    by = {t.text: t for t in tokens if t.kind == "word"}
    assert by["stehe"].vocab_id == by["auf"].vocab_id == 2
    assert by["stehe"].group is not None and by["stehe"].group == by["auf"].group
    assert by["rufe"].vocab_id == by["an"].vocab_id == 12 and by["rufe"].group != by["stehe"].group
    # Joined in a subordinate clause, and the participle from the notes.
    assert dict((w, v) for w, _s, v in _marks("Weil er früh aufsteht, ist er aufgestanden.", lex)) == {
        "Weil": None, "er": None, "früh": None, "aufsteht": 2, "ist": None, "aufgestanden": 2}


def test_prefix_alone_is_not_a_verb():
    lex = _lex(*ITEMS)
    marks = _marks("Ich warte auf dich.", lex)
    assert ("auf", "known", None) in marks          # a common word, not "aufstehen"


def test_capitalisation_nouns_vs_sentence_start():
    lex = _lex(*ITEMS)
    marks = _marks("Wir essen heute. Das Essen ist gut. Essen macht Spaß.", lex)
    ids = [(w, v) for w, _s, v in marks if w.lower() == "essen"]
    assert ids == [("essen", 6), ("Essen", 5), ("Essen", 5)]
    # A lower-case word never matches a noun: "tür" is not "Tür".
    assert ("tür", "new", None) in _marks("die tür", lex)


def test_compounds_are_not_matched_by_their_parts():
    lex = _lex(*ITEMS)
    assert ("Haustür", "new", None) in _marks("Die Haustür ist offen.", lex)
    assert ("Hundefutter", "new", None) in _marks("Das Hundefutter.", lex)


def test_punctuation_and_case_do_not_block_matches():
    lex = _lex(*ITEMS)
    marks = _marks("„Hund!“, rief sie. HUND? (Schnell.)", lex)
    assert [v for w, _s, v in marks if w.lower() == "hund"] == [1, 1]
    assert ("Schnell", "learning", 4) in marks


def test_phrases_sentences_and_exercises_are_not_word_matches():
    lex = _lex(*ITEMS)
    assert ("Vorsicht", "new", None) in _marks("Vorsicht!", lex)
    assert ("Idee", "new", None) in _marks("Eine Idee.", lex)


def test_alternatives_in_one_entry_both_match():
    lex = _lex(*ITEMS)
    marks = _marks("Das Rad wurde geklaut. Es ist gestohlen.", lex)
    assert ("geklaut", "learning", 11) in marks and ("gestohlen", "learning", 11) in marks


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def test_status_mapping_from_the_review_schedule(con):
    assert reader.status_of(None) == "learning"
    assert reader.status_of(0) == reader.status_of(srs.KNOWN_BOX - 1) == "learning"
    assert reader.status_of(srs.KNOWN_BOX) == "known"

    a = reader.analyse(con, "Der Hund kann schnell aufstehen. Die Katze schläft.")
    st = {t.text: (t.status, t.common) for t in a.tokens if t.kind == "word"}
    assert st["Hund"] == ("known", False)               # box 3
    assert st["aufstehen"] == ("learning", False)       # box 1
    assert st["schnell"] == ("learning", False)         # in the DB, never reviewed
    assert st["Katze"] == ("new", False)
    assert st["Der"] == ("known", True) and st["kann"] == ("known", True)   # common words
    items = {i["vocab_id"]: i for i in a.items.values()}
    assert set(items) == {1, 2, 4}
    assert items[2]["label"].startswith("Learning · box 1")
    assert items[4]["label"].startswith("In your words")
    assert items[1]["de"] == "der Hund" and items[1]["status"] == "known"


def test_exercise_rows_are_ignored(con):
    a = reader.analyse(con, "Die Tür.")
    assert [t.vocab_id for t in a.tokens if t.text == "Tür"] == [7]


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------

def test_lookup_of_a_db_word_makes_no_llm_call(con):
    llm = FakeLLM()
    found = reader.lookup(con, "Hunden", "Er spielt mit den Hunden.", complete=llm)
    assert found.in_db and found.source == "db" and found.vocab_id == 1
    assert found.de == "der Hund" and found.en == "dog" and found.status == "known"
    assert llm.calls == []


def test_lookup_of_a_new_word_calls_the_llm_once_and_caches(con):
    llm = FakeLLM({"katzen": KATZEN})
    sentence = "Die Katzen schlafen."
    first = reader.lookup(con, "Katzen", sentence, complete=llm)
    again = reader.lookup(con, "Katzen", sentence, complete=llm)
    assert len(llm.calls) == 1 and "Word: Katzen" in llm.calls[0][1] and sentence in llm.calls[0][1]
    assert first == again
    assert first.source == "ai" and not first.in_db and first.status == "new"
    assert first.lemma == "Katze" and first.de == "die Katze" and first.en == "cat"
    assert first.form == "plural" and first.sentence_en == "The cats sleep."


def test_lookup_finds_the_lemma_in_the_db_when_the_form_was_not_matched(con):
    # "Türchen" is not generated from "Tür", but the model says its lemma is "Tür".
    llm = FakeLLM({"türen": {**KATZEN, "lemma": "Tür", "deutsch_mit_artikel": "die Tür"}})
    assert reader.lookup(con, "Türen", "Zwei Türen.", complete=llm).vocab_id == 7   # matched directly
    assert llm.calls == []
    llm = FakeLLM({"türchen": {**KATZEN, "lemma": "Tür", "deutsch_mit_artikel": "die Tür"}})
    found = reader.lookup(con, "Türchen", "Ein Türchen.", complete=llm)
    assert found.in_db and found.vocab_id == 7 and len(llm.calls) == 1


def test_lookup_errors_become_lookup_failed(con):
    from german_pipeline.llm import LLMError

    def broken(_s, _u):
        raise LLMError("No OpenAI API key found.", "config")

    with pytest.raises(reader.LookupFailed) as e:
        reader.lookup(con, "Katzen", "Die Katzen.", complete=broken)
    assert e.value.kind == "config" and "key" in str(e.value)

    with pytest.raises(reader.LookupFailed):
        reader.lookup(con, "Katzen", "Die Katzen.", complete=lambda s, u: "not json")

    def no_openai(_s, _u):
        raise ModuleNotFoundError("No module named 'openai'")

    with pytest.raises(reader.LookupFailed) as e:
        reader.lookup(con, "Katzen", "Die Katzen.", complete=no_openai)
    assert e.value.kind == "config"


def test_parse_lookup_cleans_the_reply():
    raw = '```json\n{"lemma": " Hund ", "word_type": "Noun", "plural": "null", "englisch": "dog"}\n```'
    out = reader.parse_lookup(raw, "Hunde")
    assert out["lemma"] == "Hund" and out["word_type"] == "noun" and out["plural"] is None
    assert out["deutsch_mit_artikel"] == "Hund"
    assert reader.parse_lookup('{"word_type": "weird"}', "x")["lemma"] == "x"
    with pytest.raises(ValueError):
        reader.parse_lookup("[1, 2]", "x")


# ---------------------------------------------------------------------------
# Save + duplicates
# ---------------------------------------------------------------------------

def test_save_adds_the_word_with_its_sentence(con):
    llm = FakeLLM({"katzen": KATZEN})
    sentence = "Die Katzen schlafen im Garten."
    reader.lookup(con, "Katzen", sentence, complete=llm)            # tap first …
    res = reader.save(con, "Katzen", sentence, complete=llm)        # … then save: no 2nd call
    assert len(llm.calls) == 1
    assert res.added and not res.duplicate and res.de == "die Katze" and res.status == "learning"
    row = con.execute("SELECT de, de_mit_artikel, en, af, notes, source, word_type, plural, lemma, created_at "
                      "FROM vocab_items WHERE id = ?", (res.vocab_id,)).fetchone()
    assert row[:6] == ("Katze", "die Katze", "cat", "kat", "Substantiv, feminin", reader.SOURCE)
    assert row[6:9] == ("noun", "die Katzen", "Katze") and row[9]
    ex = con.execute("SELECT de_sentence, en_sentence, style_tag, cloze FROM examples WHERE vocab_id = ?",
                     (res.vocab_id,)).fetchall()
    assert ex == [(sentence, "The cats sleep.", "reader", "Katzen")]
    # New item: no review state yet, so the daily plan offers it as new.
    assert srs.get_state(con, res.vocab_id) is None
    # The highlighting follows: the word and its forms are now "learning".
    a = reader.analyse(con, "Eine Katze und zwei Katzen.")
    assert {t.text: t.status for t in a.tokens if t.kind == "word"}["Katzen"] == "learning"
    assert {t.text: t.vocab_id for t in a.tokens if t.kind == "word"}["Katze"] == res.vocab_id


def test_save_detects_duplicates_without_writing(con):
    llm = FakeLLM({"türchen": {**KATZEN, "lemma": "Tür", "deutsch_mit_artikel": "die Tür"}})
    before = con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0]
    # The form is in the DB: no LLM call at all.
    res = reader.save(con, "Hunden", "Mit den Hunden.", complete=llm)
    assert res.duplicate and not res.added and res.vocab_id == 1 and llm.calls == []
    # Only the model's lemma is in the DB.
    res = reader.save(con, "Türchen", "Ein Türchen.", complete=llm)
    assert res.duplicate and res.vocab_id == 7
    # A split verb: "stehe" in "… stehe … auf" is aufstehen.
    res = reader.save(con, "stehe", "Ich stehe früh auf.", complete=llm)
    assert res.duplicate and res.vocab_id == 2
    assert con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0] == before
    # Saving the same new word twice adds it once.
    llm = FakeLLM({"katzen": KATZEN})
    first = reader.save(con, "Katzen", "Die Katzen.", complete=llm)
    second = reader.save(con, "Katze", "Eine Katze.", complete=llm)
    assert first.added and second.duplicate and second.vocab_id == first.vocab_id
    assert con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0] == before + 1


def test_save_of_a_split_separable_verb_stores_a_two_part_cloze(con):
    llm = FakeLLM({"lade": {"lemma": "einladen", "deutsch_mit_artikel": "einladen", "word_type": "verb",
                            "plural": None, "englisch": "to invite", "afrikaans": "uitnooi",
                            "hinweise": "Verb, trennbar", "form": "1st person singular",
                            "sentence_en": "I invite you."}})
    res = reader.save(con, "lade", "Ich lade dich zum Essen ein.", complete=llm)
    assert res.added
    cloze = con.execute("SELECT cloze FROM examples WHERE vocab_id = ?", (res.vocab_id,)).fetchone()[0]
    assert cloze == "lade … ein"
    a = reader.analyse(con, "Sie lädt uns ein. Wir laden euch ein.")
    by = [(t.text, t.vocab_id) for t in a.tokens if t.kind == "word"]
    assert ("laden", res.vocab_id) in by and by.count(("ein", res.vocab_id)) == 2


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@pytest.fixture
def client(db):
    with TestClient(api.create_app(db)) as c:
        yield c


@pytest.fixture
def fake_llm(monkeypatch):
    llm = FakeLLM({"katzen": KATZEN})
    monkeypatch.setattr(reader, "_default_complete", llm)
    return llm


def test_api_analyse(client, fake_llm):
    text = "Der Hund steht früh auf. Die Katzen schlafen."
    r = client.post("/reader/analyse", json={"text": text})
    assert r.status_code == 200
    body = r.json()
    assert "".join(t["text"] for t in body["tokens"]) == text
    assert body["sentences"] == ["Der Hund steht früh auf.", "Die Katzen schlafen."]
    words = {t["text"]: t for t in body["tokens"] if t["kind"] == "word"}
    assert words["Hund"]["status"] == "known" and words["Hund"]["vocab_id"] == 1
    assert words["steht"]["group"] == words["auf"]["group"] and words["auf"]["vocab_id"] == 2
    assert words["Katzen"]["status"] == "new" and "vocab_id" not in words["Katzen"]
    assert words["Der"]["common"] is True
    assert {i["vocab_id"] for i in body["items"]} == {1, 2}
    assert fake_llm.calls == []


def test_api_analyse_rejects_empty_and_huge_texts(client):
    assert client.post("/reader/analyse", json={"text": ""}).status_code == 422
    assert client.post("/reader/analyse", json={"text": "a" * (reader.MAX_TEXT + 1)}).status_code == 422


def test_api_lookup_and_save_then_highlighting_updates(client, db, fake_llm):
    text = "Die Katzen schlafen."
    r = client.post("/reader/lookup", json={"word": "Katzen", "sentence": text})
    assert r.status_code == 200 and r.json()["source"] == "ai" and r.json()["de"] == "die Katze"
    r = client.post("/reader/save", json={"word": "Katzen", "sentence": text})
    assert r.status_code == 200
    saved = r.json()
    assert saved["added"] and not saved["duplicate"] and saved["status"] == "learning"
    assert len(fake_llm.calls) == 1                  # the save reused the lookup
    words = {t["text"]: t for t in client.post("/reader/analyse", json={"text": text}).json()["tokens"]}
    assert words["Katzen"]["status"] == "learning" and words["Katzen"]["vocab_id"] == saved["vocab_id"]
    again = client.post("/reader/save", json={"word": "Katzen", "sentence": text}).json()
    assert again["duplicate"] and not again["added"] and again["vocab_id"] == saved["vocab_id"]
    # A word in the DB: looked up without the LLM.
    r = client.post("/reader/lookup", json={"word": "Hund", "sentence": "Der Hund."})
    assert r.json()["source"] == "db" and r.json()["vocab_id"] == 1 and len(fake_llm.calls) == 1


def test_api_lookup_errors(client, monkeypatch):
    from german_pipeline.llm import LLMError

    def no_key(_s, _u):
        raise LLMError("No OpenAI API key found.", "config")

    monkeypatch.setattr(reader, "_default_complete", no_key)
    r = client.post("/reader/lookup", json={"word": "Katzen", "sentence": "Die Katzen."})
    assert r.status_code == 503 and "key" in r.json()["detail"]

    def down(_s, _u):
        raise LLMError("Can't reach OpenAI.", "network")

    monkeypatch.setattr(reader, "_default_complete", down)
    r = client.post("/reader/save", json={"word": "Katzen", "sentence": "Die Katzen."})
    assert r.status_code == 502
    assert client.post("/reader/lookup", json={"word": "", "sentence": ""}).status_code == 422


def test_reader_page_is_served(client):
    r = client.get("/app/reader/")
    assert r.status_code == 200 and "reader.js" in r.text
    assert client.get("/app/reader/reader.js").status_code == 200
