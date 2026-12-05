"""The Reader for French texts (issue #115). Temporary DBs and a fake LLM only."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, reader, srs, storage

FR_ITEMS = [
    # id, de, de_mit_artikel, en, notes, word_type, plural
    (1, "école", "l'école", "school", "noun, feminine", "noun", "les écoles"),
    (2, "prendre", "prendre", "to take", "verb", "verb", None),
    (3, "heureux", "heureux", "happy", "adjective", "adjective", None),
    (4, "cheval", "le cheval", "horse", "noun, masculine", "noun", "les chevaux"),
    (5, "lever", "se lever", "to get up", "verb, pronominal", "verb", None),
    (6, "aller", "aller", "to go", "verb", "verb", None),
    (7, "rendez-vous", "le rendez-vous", "appointment", "noun, masculine", "noun", None),
    (8, "aujourd'hui", "aujourd'hui", "today", "adverb", "adverb", None),
    (9, "beau", "beau", "beautiful", "adjective", "adjective", None),
    (10, "finir", "finir", "to finish", "verb", "verb", None),
    (11, "bateau", "le bateau", "boat", "noun, masculine", "noun", None),
    (12, "grand", "grand", "big", "adjective", "adjective", None),
    (13, "souvenir", "se souvenir de", "to remember", "verb, pronominal", "verb", None),
    (14, "chat", "le chat", "cat", "noun, masculine", "noun", None),
]


def _db(path: Path) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for r in FR_ITEMS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, word_type, plural, source, "
                    "language) VALUES (?, ?, ?, ?, ?, ?, ?, 'pipeline:fr', 'fr')", r)
    # German items: one spelled like a French word, one the same as a French item.
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                "VALUES (50, 'Chat', 'der Chat', 'chat', 'Substantiv', 'pipeline:de')")
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                "VALUES (51, 'tôt', 'tôt', 'early (not German)', 'Adverb', 'pipeline:de')")
    # The German item is known; the French "chat" is in box 1.
    for vid, box in ((50, srs.KNOWN_BOX + 1), (51, srs.KNOWN_BOX + 1), (14, 1)):
        con.execute("INSERT INTO review_state (vocab_id, box, due_date, introduced_on, updated_at) "
                    "VALUES (?, ?, '2099-01-01', '2026-01-01', '2026-01-01')", (vid, box))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _db(tmp_path / "fr.db")


@pytest.fixture
def con(db):
    c = storage.connect(db)
    yield c
    c.close()


def _words(analysis) -> dict[str, tuple]:
    return {t.text: (t.status, t.vocab_id) for t in analysis.tokens if t.kind == "word"}


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, words", [
    ("L'école", ["L'", "école"]),
    ("l’enfant", ["l’", "enfant"]),
    ("J'aime qu'il vienne", ["J'", "aime", "qu'", "il", "vienne"]),
    ("jusqu'à lorsqu'elle", ["jusqu'", "à", "lorsqu'", "elle"]),
    ("d'abord n'est s'il c'est m'appelle t'aime", ["d'", "abord", "n'", "est", "s'", "il", "c'", "est",
                                                  "m'", "appelle", "t'", "aime"]),
    ("aujourd'hui", ["aujourd'hui"]),
    ("a-t-il", ["a", "il"]),
    ("Dis-moi, est-ce vrai ? Vas-y !", ["Dis", "moi", "est", "ce", "vrai", "Vas", "y"]),
    ("Va-t'en", ["Va", "t'", "en"]),
    ("peut-être grand-mère celui-ci", ["peut-être", "grand-mère", "celui-ci"]),
])
def test_french_tokens(text, words):
    tokens, _ = reader.tokenize(text, "fr")
    assert "".join(t.text for t in tokens) == text
    assert [t.text for t in tokens if t.kind == "word"] == words


def test_a_hyphenated_vocab_item_stays_whole():
    tokens, _ = reader.tokenize("un rendez-vous", "fr", frozenset({"rendez-vous"}))
    assert [t.text for t in tokens if t.kind == "word"] == ["un", "rendez-vous"]
    tokens, _ = reader.tokenize("un rendez-vous", "fr")
    assert [t.text for t in tokens if t.kind == "word"] == ["un", "rendez", "vous"]


def test_french_sentences():
    _, sentences = reader.tokenize("M. Dupont arrive. Il y a. Puis il part ! Et toi ?", "fr")
    assert sentences == ["M. Dupont arrive.", "Il y a.", "Puis il part !", "Et toi ?"]


def test_german_tokens_are_unchanged():
    tokens, sentences = reader.tokenize("Geht's dir gut? Ich habe z. B. l'école gesagt.")
    assert [t.text for t in tokens if t.kind == "word"] == ["Geht's", "dir", "gut", "Ich", "habe", "z", "B",
                                                            "l'école", "gesagt"]
    assert sentences == ["Geht's dir gut?", "Ich habe z. B. l'école gesagt."]


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("head, forms", [
    ("cheval", {"cheval", "chevaux", "chevals"}),
    ("bateau", {"bateau", "bateaux"}),
    ("jeu", {"jeu", "jeux"}),
    ("chat", {"chat", "chats"}),
    ("prix", {"prix"}),
])
def test_noun_plurals(head, forms):
    assert forms <= reader.fr_noun_forms(head)


@pytest.mark.parametrize("head, forms", [
    ("grand", {"grand", "grande", "grands", "grandes"}),
    ("heureux", {"heureux", "heureuse", "heureuses"}),
    ("actif", {"actifs", "active", "actives"}),
    ("cher", {"chère", "chères"}),
    ("ancien", {"ancienne"}), ("bon", {"bonne", "bons"}), ("cruel", {"cruelle"}),
    ("national", {"nationaux", "nationale", "nationales"}),
    ("rouge", {"rouge", "rouges"}),
    ("beau", {"bel", "belle", "beaux", "belles"}),
    ("blanc", {"blanche", "blanches"}),
    ("long", {"longue"}),
])
def test_adjective_forms(head, forms):
    assert forms <= reader.fr_adjective_forms(head)


def test_head_words():
    item = {"de": "école", "de_mit_artikel": "l'école", "notes": "noun, feminine"}
    assert reader.headwords(item, "fr") == ["école"]
    assert reader.headwords({"de": "souvenir", "de_mit_artikel": "se souvenir de", "word_type": "verb"},
                            "fr") == ["souvenir"]
    assert reader.headwords({"de": "asseoir", "de_mit_artikel": "s'asseoir", "word_type": "verb"},
                            "fr") == ["asseoir"]
    assert reader.kind_of({"de_mit_artikel": "la maison", "notes": ""}, "fr") == "noun"
    assert reader.kind_of({"de_mit_artikel": "manger", "notes": "verbe"}, "fr") == "verb"


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

TEXT = ("L'école est belle aujourd'hui. Nous prenons les chevaux ; a-t-il pris le cheval ? "
        "Elles se sont levées tôt, heureuses. Va-t'en ! J'ai un rendez-vous. "
        "Les beaux bateaux finissaient. Je me souviens du chat.")


def test_french_text_is_matched_with_its_forms(con):
    a = reader.analyse(con, TEXT, language="fr")
    w = _words(a)
    assert "".join(t.text for t in a.tokens) == TEXT
    expected = {"école": 1, "prenons": 2, "pris": 2, "heureuses": 3, "chevaux": 4, "cheval": 4,
                "levées": 5, "rendez-vous": 7, "aujourd'hui": 8, "belle": 9, "beaux": 9,
                "bateaux": 11, "finissaient": 10, "souviens": 13, "chat": 14, "Va": 6}
    assert {k: w[k][1] for k in expected} == expected
    for function_word in ("L'", "J'", "est", "les", "se", "sont", "t'", "en", "il", "un"):
        assert w[function_word][0] == "known", function_word
    assert set(a.items) == set(expected.values())


def test_status_comes_from_the_french_schedule_only(con):
    a = reader.analyse(con, TEXT, language="fr")
    w = _words(a)
    assert w["chat"] == ("learning", 14)          # French item in box 1, not the known German "Chat"
    assert w["tôt"] == ("new", None)              # a German item spelled "tôt" is not French
    assert a.items[14]["status"] == "learning"


def test_german_analysis_ignores_french_items(con):
    a = reader.analyse(con, "Der Chat ist gut. L'école.")
    w = _words(a)
    assert w["Chat"] == ("known", 50)
    assert w["L'école"] == ("new", None)


# ---------------------------------------------------------------------------
# Lookup and save (fake LLM)
# ---------------------------------------------------------------------------

class FakeLLM:
    def __init__(self, reply: dict):
        self.reply = reply
        self.calls = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        return json.dumps(self.reply)


MAISON = {"lemma": "maison", "with_article": "la maison", "word_type": "noun", "plural": "les maisons",
          "en": "house", "notes": "noun, feminine", "form": "", "sentence_en": "The house is red."}


@pytest.fixture(autouse=True)
def _fresh_cache():
    reader.clear_cache()
    yield
    reader.clear_cache()


def test_lookup_prompt_comes_from_the_profile():
    p = reader.lookup_prompt("fr")
    assert "French text" in p and "le / la" in p and "l'ami" in p and "Afrikaans" not in p
    assert reader.lookup_prompt("de") is reader.LOOKUP_SYSTEM_PROMPT


def test_french_lookup_uses_the_french_prompt(con):
    llm = FakeLLM(MAISON)
    found = reader.lookup(con, "maison", "La maison est rouge.", complete=llm, language="fr")
    assert found.source == "ai" and found.de == "la maison" and found.en == "house"
    assert found.notes == "noun, feminine" and found.plural == "les maisons" and found.af == ""
    (system, user), = llm.calls
    assert system == reader.lookup_prompt("fr") and "Word: maison" in user


def test_french_lookup_of_a_stored_word_needs_no_llm(con):
    llm = FakeLLM(MAISON)
    found = reader.lookup(con, "chevaux", "Nous prenons les chevaux.", complete=llm, language="fr")
    assert found.source == "db" and found.vocab_id == 4 and found.lemma == "cheval" and not llm.calls


def test_the_cache_is_per_language(con):
    fr = FakeLLM(MAISON)
    reader.ai_lookup("Rose", "Die Rose.", fr, "fr")
    de = FakeLLM({"lemma": "Rose", "deutsch_mit_artikel": "die Rose", "word_type": "noun", "englisch": "rose"})
    assert reader.ai_lookup("Rose", "Die Rose.", de, "de")["deutsch_mit_artikel"] == "die Rose"
    assert len(fr.calls) == len(de.calls) == 1


def test_french_save_stores_a_french_item_with_its_sentence(con):
    llm = FakeLLM(MAISON)
    res = reader.save(con, "maison", "La maison est rouge.", complete=llm, language="fr")
    assert res.added and not res.duplicate and res.de == "la maison"
    row = con.execute("SELECT de, de_mit_artikel, en, language, source, word_type, plural, af "
                      "FROM vocab_items WHERE id = ?", (res.vocab_id,)).fetchone()
    assert row == ("maison", "la maison", "house", "fr", reader.SOURCE, "noun", "les maisons", "")
    ex = con.execute("SELECT de_sentence, en_sentence, cloze, style_tag FROM examples WHERE vocab_id = ?",
                     (res.vocab_id,)).fetchone()
    assert ex == ("La maison est rouge.", "The house is red.", "maison", reader.EXAMPLE_STYLE)
    again = reader.save(con, "maisons", "Les maisons.", complete=FakeLLM(MAISON), language="fr")
    assert again.duplicate and again.vocab_id == res.vocab_id


def test_french_save_of_a_stored_form_is_a_duplicate(con):
    llm = FakeLLM(MAISON)
    res = reader.save(con, "prenons", "Nous prenons le train.", complete=llm, language="fr")
    assert res.duplicate and res.vocab_id == 2 and not llm.calls


def test_a_french_word_is_saved_even_when_german_has_it(con):
    llm = FakeLLM({"lemma": "tôt", "with_article": "tôt", "word_type": "adverb", "en": "early",
                   "notes": "adverb", "form": "", "sentence_en": "I get up early."})
    res = reader.save(con, "tôt", "Je me lève tôt.", complete=llm, language="fr")
    assert res.added and res.vocab_id != 51


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@pytest.fixture
def client(db, monkeypatch):
    llm = FakeLLM(MAISON)
    monkeypatch.setattr(reader, "_default_complete", llm)
    with TestClient(api.create_app(db)) as c:
        c.llm = llm
        yield c


def test_api_reads_french_with_lang(client):
    r = client.post("/reader/analyse?lang=fr", json={"text": "L'école et les chevaux."})
    assert r.status_code == 200
    words = [(t["text"], t.get("vocab_id")) for t in r.json()["tokens"] if t["kind"] == "word"]
    assert words == [("L'", None), ("école", 1), ("et", None), ("les", None), ("chevaux", 4)]
    assert {it["vocab_id"] for it in r.json()["items"]} == {1, 4}


def test_api_german_reader_is_unchanged_without_lang(client):
    plain = client.post("/reader/analyse", json={"text": "Der Chat. L'école."}).json()
    de = client.post("/reader/analyse?lang=de", json={"text": "Der Chat. L'école."}).json()
    assert plain == de
    assert [t["text"] for t in plain["tokens"] if t["kind"] == "word"] == ["Der", "Chat", "L'école"]


def test_api_french_lookup_and_save(client, db):
    r = client.post("/reader/lookup?lang=fr", json={"word": "maison", "sentence": "La maison est rouge."})
    assert r.status_code == 200 and r.json()["de"] == "la maison" and r.json()["source"] == "ai"
    r = client.post("/reader/save?lang=fr", json={"word": "maison", "sentence": "La maison est rouge."})
    assert r.status_code == 200 and r.json()["added"]
    assert len(client.llm.calls) == 1                     # the save reused the cached lookup
    con = storage.connect(db)
    assert con.execute("SELECT language FROM vocab_items WHERE id = ?", (r.json()["vocab_id"],)).fetchone() == ("fr",)
    con.close()


def test_api_unknown_language_is_refused(client):
    assert client.post("/reader/analyse?lang=xx", json={"text": "x"}).status_code == 422


# ---------------------------------------------------------------------------
# Phone app
# ---------------------------------------------------------------------------

PHONE = ROOT / "phone_app"


def test_phone_reader_sends_the_language():
    js = (PHONE / "reader" / "reader.js").read_text(encoding="utf-8")
    assert "const LANG_KEY = 'phone.language';" in js
    assert "fetch(`${path}?lang=${encodeURIComponent(LANG)}`" in js
    assert "lang: 'de'" not in js and "German text" not in js
    assert "const TEXT_KEY = LANG === 'de' ? 'reader.text' : `reader.text.${LANG}`;" in js


def test_phone_home_shows_the_reader_for_every_language():
    js = (PHONE / "app.js").read_text(encoding="utf-8")
    assert "const links = langCode() === 'de' ? [tutorLink, trees, readerLink] : [tutorLink, readerLink];" in js
