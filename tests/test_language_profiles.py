"""Tests for the language profiles (issue #101). Temporary DBs only."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, chat_import, drills, grade, languages, storage

DE = languages.get("de")
FR = languages.get("fr")


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def test_registry_finds_one_profile_per_module():
    assert languages.codes() == ["de", "fr"]
    assert languages.get() is DE and languages.get(None) is DE
    assert [p.code for p in languages.all_profiles()] == ["de", "fr"]
    modules = sorted(p.stem for p in (ROOT / "german_pipeline" / "languages").glob("[!_]*.py"))
    assert modules == languages.codes()        # adding a language = adding a module
    with pytest.raises(KeyError):
        languages.get("xx")


def test_for_item_defaults_to_german():
    assert languages.for_item({}) is DE
    assert languages.for_item({"language": None}) is DE
    assert languages.for_item({"language": "fr"}) is FR


# ---------------------------------------------------------------------------
# French articles and elision
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("le chat", ("le", "chat")),
    ("la maison", ("la", "maison")),
    ("les enfants", ("les", "enfants")),
    ("l'école", ("l'", "école")),
    ("L’Hôpital", ("l'", "Hôpital")),
    ("Le Chat", ("le", "Chat")),
    ("lecture", None),
    ("laver", None),
    ("chat", None),
])
def test_french_split_article(text, expected):
    assert FR.split_article(text) == expected


def test_french_genders():
    assert FR.gender_of("le") == "masculine" and FR.gender_of("la") == "feminine"
    assert FR.gender_of("une") == "feminine" and FR.gender_of("les") == "plural"
    assert FR.gender_of("l'") is None and FR.gender_of("l’") is None
    assert FR.article_choices == ("le", "la")
    assert FR.indefinite_articles == ("un", "une", "des")


@pytest.mark.parametrize("article, noun, expected", [
    ("la", "école", "l'école"),
    ("le", "arbre", "l'arbre"),
    ("le", "homme", "l'homme"),          # mute h
    ("la", "heure", "l'heure"),
    ("le", "héros", "le héros"),         # h aspiré
    ("la", "honte", "la honte"),
    ("le", "hibou", "le hibou"),
    ("le", "œuf", "l'œuf"),
    ("le", "yaourt", "le yaourt"),        # y: a consonant
    ("le", "chat", "le chat"),
    ("la", "maison", "la maison"),
    ("les", "écoles", "les écoles"),      # les never elides
])
def test_french_elision(article, noun, expected):
    assert FR.with_article(article, noun) == expected


def test_german_never_elides():
    assert DE.with_article("die", "Ecke") == "die Ecke"


def test_accent_keys():
    assert DE.accent_keys == ("ä", "ö", "ü", "ß")
    assert FR.accent_keys == ("é", "è", "ê", "à", "â", "ç", "ô", "û", "ù", "ë", "ï", "î", "œ")
    assert all(k in FR.accent.chars for k in FR.accent_keys)


def test_french_normalizer():
    assert FR.normalize("  L’ École ") == "l'école"
    assert FR.normalize("Aujourd’hui") == "aujourd'hui"
    assert DE.normalize("  Der   Hund ") == "der hund"
    assert DE.normalize("Straße") == "straße"          # ß survives


# ---------------------------------------------------------------------------
# Nouns, drills and grading in French
# ---------------------------------------------------------------------------

def _fr(**kw):
    return {"id": 1, "language": "fr", "en": "cat", "notes": "", **kw}


def test_french_noun_detection():
    assert FR.is_noun(_fr(de="chat", de_mit_artikel="le chat"))
    assert FR.is_noun(_fr(de="école", de_mit_artikel="l'école"))
    assert FR.is_noun(_fr(de="ami", de_mit_artikel="ami", notes="nom masculin"))
    assert not FR.is_noun(_fr(de="manger", de_mit_artikel="manger", notes="verbe"))
    assert not FR.is_noun(_fr(de="Le chat dort.", de_mit_artikel="Le chat dort."))
    # A German "Substantiv" note does not make a French noun, and vice versa.
    assert not FR.is_noun(_fr(de="x", de_mit_artikel="x", notes="Substantiv"))
    assert not DE.is_noun({"de": "x", "de_mit_artikel": "x", "notes": "nom"})


def test_french_drills_use_french_wording_and_articles():
    item = _fr(de="chat", de_mit_artikel="le chat")
    assert drills.gold_answer(item, "article") == "le"
    assert drills.gold_answer(item, "en_to_de") == "le chat"
    seen = {}
    for seed in range(40):
        d = drills.pick_drill_with_pool(item, [item], random.Random(seed))
        seen[d[0]] = d
    assert seen["en_to_de"][1] == "Translate to French: cat"
    assert seen["article"][1:3] == ("Article? ___ chat", "le")
    # l' shows no gender: no article drill, still a noun.
    ecole = _fr(de="école", de_mit_artikel="l'école", en="school")
    assert drills.gold_answer(ecole, "article") is None
    assert drills._is_noun(ecole)


def test_french_mcq_article_offers_le_la():
    pool = [_fr(id=i, de=f"mot{i}", de_mit_artikel=f"le mot{i}", en=f"word {i}") for i in range(10)]
    pool[0]["de_mit_artikel"] = "la maison"
    drill = drills.pick_drill_with_pool(pool[0], pool, random.Random(0), {"mcq_article"})
    assert drill[0] == "mcq_article"
    assert drill[1] == "Choose the correct article: ___ maison"
    assert sorted(drill[3]) == ["la", "le"] and drill[2] == "la"
    drill = drills.pick_drill_with_pool(pool[1], pool, random.Random(0), {"mcq_en_to_de"})
    assert drill[1] == "Which French matches: word 1?"


@pytest.mark.parametrize("gold, user, expected", [
    ("l'école", "l’école", (True, "")),
    ("l'école", "l' école", (True, "")),
    ("l'école", "l'ecole", (False, "accent")),       # missing accent: a mistake
    ("l'élève", "l'elève", (False, "accent")),
    ("l'œuf", "l'oeuf", (True, "accent")),           # ligature typed as oe: accepted
    ("la fenêtre", "la fenetre", (False, "accent")),
    ("la boulangerie", "la boulangrie", (True, "typo")),
    ("le chat", "la chat", (False, "")),
])
def test_french_grading(gold, user, expected):
    ok, tags, _ = grade.grade("en_to_de", gold, user, "fr")
    assert (ok, tags) == expected


def test_french_feedback_wording():
    assert grade.feedback_note(False, "accent", "l'école", language="fr") == "Watch the accents: l'école"
    assert grade.feedback_note(False, "accent", "l'école", item={"language": "fr"}) == \
        "Watch the accents: l'école"
    assert grade.feedback_note(False, "umlaut", "schön") == "Watch the umlauts and ß: schön"


def test_german_grading_unchanged_by_default():
    assert grade.grade("en_to_de", "die Tür", "die Tuer") == (True, "umlaut", None)
    assert grade.grade("en_to_de", "die Tür", "die Tur") == (False, "umlaut", None)
    assert grade.grade("en_to_de", "die Tür", "die Tuer", "de") == (True, "umlaut", None)


# ---------------------------------------------------------------------------
# Chat Import, storage, API
# ---------------------------------------------------------------------------

def test_term_key_strips_the_languages_articles():
    assert chat_import.term_key("der Hund") == "hund"
    assert chat_import.term_key("sich freuen") == "freuen"
    assert chat_import.term_key("le chat", "fr") == "chat"
    assert chat_import.term_key("l'école", "fr") == "école"
    assert chat_import.term_key("s'appeler", "fr") == "appeler"
    assert chat_import.term_key("le chat") == "le chat"          # not a German article


def test_noun_sql_is_per_language():
    sql = languages.noun_sql_case()
    assert "(language = 'de' AND (notes LIKE '%Substantiv%'" in sql
    assert "(language = 'fr' AND (" in sql


def test_items_carry_their_language():
    con = storage.connect(":memory:")
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source, language) "
                "VALUES (1, 'chat', 'le chat', 'cat', 'pipeline:t', 'fr')")
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source) "
                "VALUES (2, 'Hund', 'der Hund', 'dog', 'pipeline:t')")
    assert {r["id"]: r["language"] for r in storage.fetch_vocab_by_ids(con, [1, 2])} == {1: "fr", 2: "de"}
    items = storage.select_practice_items(con, 5, default_pipeline_only=False, language=None)
    assert {it["id"]: it["language"] for it in items} == {1: "fr", 2: "de"}


def test_api_lists_languages(tmp_path):
    db = tmp_path / "api.db"
    con = storage.connect(db)
    storage.init_db(con)
    con.close()
    with TestClient(api.create_app(db)) as client:
        r = client.get("/languages")
    assert r.status_code == 200
    de, fr = r.json()
    assert de["code"] == "de" and de["label"] == "DE" and de["accent_keys"] == ["ä", "ö", "ü", "ß"]
    assert de["greetings"] == ["Guten Morgen", "Guten Tag", "Guten Abend"]
    assert de["ui"]["app_type_placeholder"] == "Type the German…"
    assert set(de["ui"]) == {"app_type_placeholder", "app_reader_subtitle", "app_tutor_subtitle",
                             "app_correct", "app_correct_slip"}
    assert set(fr["ui"]) == set(de["ui"])
    assert fr["code"] == "fr" and fr["native_name"] == "Français" and "œ" in fr["accent_keys"]
