"""The AI tutor in French (issue #119): the prompt from the profile at the
learner's level, French word matching (verb tables, elision, phrases),
French targets, French contrast cards, the API with ``?lang=fr`` and the
phone page.  German keeps its prompt and matching (tests/test_tutor.py is
unchanged).  Temporary DBs only; the LLM is always mocked."""

from __future__ import annotations

import json
import random
import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, contrast, languages, reader, srs, storage, tutor

PHONE = ROOT / "phone_app"
PUNITIVE = ("wrong", "mistake", "error", "incorrect", "fail")

# (id, de, de_mit_artikel, en, notes, word_type, source, language)
ITEMS = [
    (1, "Termin", "der Termin", "appointment", "Substantiv", "noun", "pipeline:t", "de"),
    (2, "aufstehen", "aufstehen", "to get up", "Verb, trennbar", "verb", "pipeline:t", "de"),
    (21, "prendre", "prendre", "to take", "verb", "verb", "cefr:fr:A1", "fr"),
    (22, "avoir besoin de", "avoir besoin de", "to need", "verb", "verb", "cefr:fr:A1", "fr"),
    (23, "école", "l'école", "school", "noun, feminine", "noun", "cefr:fr:A1", "fr"),
    (24, "se souvenir de", "se souvenir de", "to remember", "verb, pronominal", "verb", "cefr:fr:A2", "fr"),
    (25, "heureux", "heureux", "happy", "adjective", "adjective", "cefr:fr:A2", "fr"),
    (26, "faire la cuisine", "faire la cuisine", "to cook", "verb", "verb", "cefr:fr:A2", "fr"),
    (27, "chat", "le chat", "cat", "noun, masculine", "noun", "cefr:fr:A1", "fr"),
    (28, "Je voudrais un café, s'il vous plaît.", "Je voudrais un café, s'il vous plaît.",
     "I'd like a coffee, please.", "phrase", "phrase", "cefr:fr:A1", "fr"),     # a sentence: never a target
]


def _make_db(path: Path) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for row in ITEMS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, word_type, source, language) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
    today = srs.today()
    for vid, box, due_in in ((1, 1, -1), (2, 0, 0), (21, 1, -2), (22, 0, 0), (23, 2, 3), (24, 1, 4),
                             (28, 0, -1)):
        srs.save_state(con, srs.ReviewState(vocab_id=vid, box=box, due_date=today + timedelta(days=due_in),
                                            introduced_on=today - timedelta(days=10)))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "fr.db")


@pytest.fixture
def con(db):
    c = storage.connect(db)
    yield c
    c.close()


def _fr_items(con):
    return reader.load_items(con, "fr")


def _targets(con, ids):
    return tutor.load_targets(con, ids, "fr")


def _reply(reply="Super ! Et qu'est-ce que tu prends le matin ?", corrections=(), reply_en="Great!"):
    return json.dumps({"reply": reply, "reply_en": reply_en, "corrections": list(corrections)})


ALLER = {"wrong": "ai allé", "right": "suis allé", "sentence": "Je suis allé à l'école.",
         "sentence_en": "I went to school.", "note": "aller forms its passé composé with être."}


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

def test_german_prompt_is_unchanged():
    assert tutor.system_prompt() is tutor.SYSTEM_PROMPT
    assert tutor.system_prompt("de", "A1") is tutor.SYSTEM_PROMPT
    targets = [tutor.Target(1, "der Termin", "appointment", "due")]
    assert (tutor.build_messages(targets, "Arbeit", [], None, turn=0)
            == tutor.build_messages(targets, "Arbeit", [], None, turn=0, language="de", level="C1"))
    assert tutor.TOPICS == ("Alltag", "Arbeit", "Wochenende", "Essen & Trinken", "Reisen", "Familie & Freunde")
    assert tutor.topics() == tutor.topics("de") == tutor.TOPICS


def test_french_prompt_comes_from_the_profile_at_the_learners_level():
    targets = [tutor.Target(21, "prendre", "to take", "due"), tutor.Target(23, "l'école", "school", "weak")]
    msgs = tutor.build_messages(targets, "Le travail", [], None, turn=0, language="fr", level="A2")
    system = msgs[0]["content"]
    assert "patient French tutor" in system and "their French is about A2" in system
    assert "Simple, natural French for a learner at about A2" in system
    assert "- prendre — to take\n- l'école — school" in system and "Topic: Le travail" in system
    assert languages.get("fr").prompt["tutor_problems"] in system
    assert "aller forms its passé composé with être." in system
    assert "German tutor" not in system and "Afrikaans" in system           # other languages, as context
    assert '{"reply": "<your French reply>"' in system and "{targets}" not in system
    assert 'Never say "wrong"' in system                                      # non-punitive (#59)
    assert msgs[-1] == {"role": "user", "content": "[start]"}


def test_french_prompt_turn_rules_and_default_level():
    targets = [tutor.Target(21, "prendre", "to take", "due")]
    mid = tutor.build_messages(targets, "", [], "Je prends le bus.", turn=3, language="fr")
    assert "learner message 3 of 8" in mid[0]["content"] and "about A1" in mid[0]["content"]
    last = tutor.build_messages(targets, "", [], "Salut", turn=tutor.MAX_TURNS, language="fr", level="B1")
    assert "say goodbye" in last[0]["content"] and "about B1" in last[0]["content"]


def test_french_topics_come_from_the_profile():
    assert tutor.topics("fr") == languages.get("fr").tutor_topics
    assert "Le travail" in tutor.topics("fr")
    assert languages.get("de").tutor_topics == tutor.TOPICS


# ---------------------------------------------------------------------------
# The learner's level
# ---------------------------------------------------------------------------

def _add_practised(con, start, n, source, language="fr", word_type=None):
    today = srs.today()
    for i in range(start, start + n):
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source, language, word_type) "
                    "VALUES (?, ?, ?, 'x', ?, ?, ?)", (i, f"m{i}", f"m{i}", source, language, word_type))
        srs.save_state(con, srs.ReviewState(vocab_id=i, box=1, due_date=today, introduced_on=today))
    con.commit()


def test_learner_level(con):
    # Practised so far: 2 A1 and 1 A2 French words (the fixture); fewer than 20 of any.
    assert tutor.learner_level(con, "fr") == "A1"
    _add_practised(con, 100, 20, "cefr:fr:A2")
    assert tutor.learner_level(con, "fr") == "A2"
    _add_practised(con, 200, 5, "cefr:fr:B1")                  # a few B1 words don't make B1 yet
    assert tutor.learner_level(con, "fr") == "A2"
    _add_practised(con, 300, 15, "pipeline:fr_b1")
    assert tutor.learner_level(con, "fr") == "B1"
    # Grammar exercises, contrast cards and other languages don't count.
    _add_practised(con, 400, 30, "explainer:fr-b2")
    _add_practised(con, 500, 30, "cefr:fr:B2", word_type=contrast.WORD_TYPE)
    _add_practised(con, 600, 30, "cefr:de:B2", language="de")
    assert tutor.learner_level(con, "fr") == "B1"


def test_learner_level_without_levels(tmp_path):
    con = storage.connect(tmp_path / "empty.db")
    storage.init_db(con)
    try:
        assert tutor.learner_level(con, "fr") == tutor.DEFAULT_LEVEL == "A1"
        _add_practised(con, 1, 3, "pipeline:reader")           # no level in the source
        assert tutor.learner_level(con, "fr") == "A1"
        _add_practised(con, 10, 2, "cefr:fr:B1")
        assert tutor.learner_level(con, "fr") == "B1"            # the lowest level seen
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Words used
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, used", [
    ("J'ai pris le bus.", [21]),                                  # verb tables
    ("Nous prenons le train.", [21]),
    ("Les écoles sont fermées.", [23]),                           # plural
    ("Je vais à l'école.", [23]),                                 # elision
    ("L'école est loin.", [23]),
    ("Nous avons besoin d'aide.", [22]),                          # phrase: its words in one sentence
    ("J'en ai besoin.", [22]),
    ("J'ai un chat.", [27]),                                      # "avoir" alone is not "avoir besoin de"
    ("Je me souviens de toi.", [24]),
    ("Elles sont heureuses.", [25]),                              # feminine plural
    ("Hier, j'ai fait la cuisine.", [26]),
    ("Je fais du sport. La cuisine est belle.", []),              # not in one sentence
    ("Je prends le chat à l'école, heureux.", [21, 23, 25, 27]),
    ("", []),
])
def test_used_ids_in_french(con, text, used):
    targets = _targets(con, [21, 22, 23, 24, 25, 26, 27])
    assert tutor.used_ids(_fr_items(con), targets, text, "fr") == used
    assert tutor.used_ids(con, targets, text, "fr") == used        # from the DB too


def test_french_phrase_written_out_in_full(con):
    targets = _targets(con, [22, 26])
    assert tutor.used_ids(con, targets, "Tu as besoin de rien ? On va avoir besoin de pain.", "fr") == [22]
    assert tutor.used_ids(con, targets, "faire la cuisine, c'est sympa", "fr") == [26]


def test_french_and_german_words_never_mix(con):
    fr = _targets(con, [27])
    de = tutor.load_targets(con, [1, 2])
    assert tutor.used_ids(con, fr, "Der Termin ist morgen.", "fr") == []
    assert tutor.used_ids(con, de, "Le chat dort.") == []
    assert [t.vocab_id for t in tutor.load_targets(con, [1, 21, 27])] == [1]
    assert [t.vocab_id for t in tutor.load_targets(con, [1, 21, 27], "fr")] == [21, 27]


# ---------------------------------------------------------------------------
# Words in play
# ---------------------------------------------------------------------------

def test_pick_targets_in_french(con):
    targets = tutor.pick_targets(con, 4, rng=random.Random(1), language="fr")
    ids = [t.vocab_id for t in targets]
    assert len(ids) == 4 and set(ids) <= {21, 22, 23, 24, 25, 26, 27}
    assert {21, 22} & set(ids)                                   # due ones first
    assert 28 not in ids                                         # a sentence: never a target
    assert all(t.reason in ("due", "weak", "learning") for t in targets)
    german = [t.vocab_id for t in tutor.pick_targets(con, 3, rng=random.Random(1))]
    assert set(german) <= {1, 2}


# ---------------------------------------------------------------------------
# Saving French contrast cards
# ---------------------------------------------------------------------------

def test_save_makes_french_contrast_cards(con):
    c = tutor.parse_correction(ALLER, "Hier, j'ai allé à l'école.")
    assert c is not None and (c.wrong, c.right) == ("ai", "suis")
    res = tutor.save(con, [c], "fr")
    assert len(res) == 1 and res[0].added
    vid = res[0].vocab_id
    row = con.execute("SELECT de, language, word_type, source, notes FROM vocab_items WHERE id = ?",
                      (vid,)).fetchone()
    assert row[:4] == ("suis", "fr", contrast.WORD_TYPE, tutor.SOURCE)
    assert "instead of: ai" in row[4]
    ex = con.execute("SELECT de_sentence, cloze FROM examples WHERE vocab_id = ?", (vid,)).fetchone()
    assert ex == ("Je suis allé à l'école.", "suis")
    # Saved once per language: again in French is a duplicate, in German it is not.
    assert tutor.save(con, [c], "fr")[0].duplicate
    assert tutor._saved_cards(con, "fr") == {c.key: vid}
    assert tutor._saved_cards(con) == {}
    # The card is not a word for the Reader or the tutor.
    assert vid not in {it["id"] for it in reader.load_items(con, "fr")}


def test_summary_marks_saved_french_cards(con):
    c = tutor.parse_correction(ALLER, "J'ai allé à l'école.")
    vid = tutor.save(con, [c], "fr")[0].vocab_id
    targets = _targets(con, [21, 23])
    history = [tutor.Message("tutor", "Salut !"), tutor.Message("learner", "J'ai allé à l'école.")]
    s = tutor.summarize(con, targets, history, [c, c], "fr")
    assert s.used == [23] and s.unused == [21] and s.learner_turns == 1
    assert len(s.corrections) == 1 and s.corrections[0].saved_id == vid
    assert tutor.summarize(con, targets, history, [c]).corrections[0].saved_id is None   # German cards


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
        if messages[-1]["content"] == "[start]":
            return _reply(reply="Salut ! Tu prends le bus pour aller à l'école ?", reply_en="Hi!")
        return _reply(reply="Ah, tu es allé à l'école en bus !", corrections=[ALLER])

    monkeypatch.setattr(tutor, "_default_complete", llm)
    return calls


def test_api_french_conversation(client, fake_llm, db):
    r = client.post("/tutor/start?lang=fr", json={"topic": "Le travail", "n": 4})
    assert r.status_code == 200, r.text
    start = r.json()
    ids = [t["vocab_id"] for t in start["targets"]]
    assert len(ids) == 4 and set(ids) <= {21, 22, 23, 24, 25, 26, 27}
    assert start["topics"] == list(languages.get("fr").tutor_topics)
    system = fake_llm[-1][0]["content"]
    assert "patient French tutor" in system and "about A1" in system and "Topic: Le travail" in system

    ids = [21, 23, 25, 27]
    history = [{"role": "tutor", "text": start["reply"]}]
    msg = "Hier, j'ai allé à l'école et j'ai pris le bus."
    turn = client.post("/tutor/turn?lang=fr", json={"targets": ids, "topic": "Le travail",
                                                    "history": history, "message": msg})
    assert turn.status_code == 200, turn.text
    turn = turn.json()
    assert turn["used"] == [21, 23] and turn["turn"] == 1
    assert (turn["corrections"][0]["wrong"], turn["corrections"][0]["right"]) == ("ai", "suis")
    assert "learner message 1 of 8" in fake_llm[-1][0]["content"]
    history += [{"role": "learner", "text": msg}, {"role": "tutor", "text": turn["reply"]}]

    fin = client.post("/tutor/finish?lang=fr", json={"targets": ids, "history": history,
                                                     "corrections": turn["corrections"]}).json()
    assert fin["used"] == [21, 23] and fin["unused"] == [25, 27]
    assert len(fake_llm) == 2                                    # no LLM call

    saved = client.post("/tutor/save?lang=fr", json={"corrections": fin["corrections"]}).json()
    assert saved["added"] == 1
    vid = saved["results"][0]["vocab_id"]
    c = storage.connect(db)
    try:
        assert c.execute("SELECT language FROM vocab_items WHERE id = ?", (vid,)).fetchone()[0] == "fr"
    finally:
        c.close()

    # A new item in the French plan, not in the German one.
    fr_plan = {q["vocab_id"] for q in client.get("/queue", params={"lang": "fr", "seed": 1}).json()["items"]}
    de_plan = {q["vocab_id"] for q in client.get("/queue", params={"seed": 1}).json()["items"]}
    assert vid in fr_plan and vid not in de_plan

    cards = client.get(f"/tutor/cards?ids={vid}&lang=fr").json()
    assert len(cards) == 1 and cards[0]["drill_type"] == "contrast"
    assert cards[0]["prompt"].startswith("Je ____ allé à l'école.")
    assert client.get(f"/tutor/cards?ids={vid}").json() == []   # not a German card

    # Practised like any card (the phone sends no lang with a cards session).
    ans = client.post("/answers", json={"vocab_id": vid, "drill_type": "contrast", "prompt": cards[0]["prompt"],
                                        "answer": "suis", "session_id": "tutor-fr"}).json()
    assert ans["correct"] and ans["expected"] == "suis"
    assert ans["note"] == "aller forms its passé composé with être."



def test_api_french_level_follows_practised_words(client, fake_llm, db):
    c = storage.connect(db)
    try:
        _add_practised(c, 100, 25, "cefr:fr:A2")
    finally:
        c.close()
    client.post("/tutor/start?lang=fr", json={"topic": ""})
    assert "about A2" in fake_llm[-1][0]["content"]
    client.post("/tutor/start", json={"topic": ""})
    assert fake_llm[-1][0]["content"].startswith("You are a warm, patient German tutor")
    assert "about A2" not in fake_llm[-1][0]["content"]


def test_api_rejects_words_of_the_other_language(client, fake_llm):
    r = client.post("/tutor/turn?lang=fr", json={"targets": [1, 2], "topic": "", "history": [],
                                                 "message": "Bonjour"})
    assert r.status_code == 422
    assert not any(w in r.json()["detail"].lower() for w in PUNITIVE)
    assert len(fake_llm) == 0


def test_api_french_start_without_words(tmp_path, fake_llm):
    path = tmp_path / "de-only.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes) "
                "VALUES (1, 'Termin', 'der Termin', 'appointment', 'Substantiv')")
    con.commit()
    con.close()
    with TestClient(api.create_app(path)) as c:
        r = c.post("/tutor/start?lang=fr", json={"topic": ""})
    assert r.status_code == 409 and "add or practise some words first" in r.json()["detail"]
    assert len(fake_llm) == 0


# ---------------------------------------------------------------------------
# Phone
# ---------------------------------------------------------------------------

def test_phone_home_shows_the_tutor_for_every_language():
    js = (PHONE / "app.js").read_text(encoding="utf-8")
    assert "const links = langCode() === 'de' ? [tutorLink, trees, readerLink] : [tutorLink, readerLink];" in js
    assert "fetch(withLang(`/tutor/cards?ids=${encodeURIComponent(ids)}`))" in js


def test_phone_tutor_page_follows_the_language():
    js = (PHONE / "tutor" / "tutor.js").read_text(encoding="utf-8")
    assert "const LANG_KEY = 'phone.language';" in js
    assert "fetch(`${path}?lang=${encodeURIComponent(LANG)}`" in js
    assert "const KEY = LANG === 'de' ? 'tutor.state' : `tutor.state.${LANG}`;" in js
    assert "lang: 'de'" not in js and "UMLAUT_KEYS" not in js
    assert "'Your message in German'" not in js and "'A short chat in German." not in js
    # The topics on the page are the profiles' topics.
    for code in ("de", "fr"):
        m = re.search(rf"\n    {code}: \{{.*?topics: \[(.*?)\] \}}", js, re.S)
        assert m, code
        assert tuple(re.findall(r"'([^']+)'", m.group(1))) == languages.get(code).tutor_topics
    # The French keys are the profile's accent keys.
    m = re.search(r"fr: \{ name: 'French', keys: \[(.*?)\]", js)
    assert tuple(re.findall(r"'([^']+)'", m.group(1))) == languages.get("fr").accent_keys
    html = (PHONE / "tutor" / "index.html").read_text(encoding="utf-8")
    assert "<title>Lingua · Tutor</title>" in html and "localStorage.getItem('phone.language.name')" in html
