"""The language switch: `lang` in the API, the phone app and Streamlit (issue #103).

Temporary DBs only.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)   # AppTest resolves page paths from the repo root

from german_pipeline import api, daily, sessions, storage
import ui_utils

DE_IDS = range(1, 13)          # German items 1–12
FR_IDS = range(31, 43)         # French items 31–42
PUNITIVE = ("reset", "lost", "missed", "broke", "overdue", "fail")


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "switch.db"
    con = storage.connect(path)
    storage.init_db(con)
    for i in DE_IDS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                    "VALUES (?, ?, ?, ?, 'Substantiv', 'pipeline:t')",
                    (i, f"Wort{i}", f"das Wort{i}", f"word{i}"))
    for i in FR_IDS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source, language) "
                    "VALUES (?, ?, ?, ?, 'noun, masculine', 'pipeline:t', 'fr')",
                    (i, f"mot{i}", f"le mot{i}", f"word{i}"))
    daily.set_settings(con, goal=5, new_per_day=10)
    daily.set_settings(con, goal=6, new_per_day=8, language="fr")
    con.close()
    return path


def _answer(c: TestClient, vocab_id: int, session_id: str, **extra):
    return c.post("/answers", json={"vocab_id": vocab_id, "drill_type": "en_to_de",
                                    "prompt": f"word{vocab_id}", "answer": "x",
                                    "session_id": session_id, **extra})


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def test_clients_without_lang_get_german(db):
    with TestClient(api.create_app(db)) as c:
        plain = c.get("/queue", params={"seed": 1}).json()
        de = c.get("/queue", params={"seed": 1, "lang": "de"}).json()
        old = c.get("/queue", params={"seed": 1, "language": "de"}).json()
    assert plain["language"] == "de" and plain == de == old
    assert {i["vocab_id"] for i in plain["items"]} <= set(DE_IDS)
    assert plain["goal"]["goal"] == 5 and plain["plan"]["new_cap"] == 10


def test_lang_fr_gives_the_french_queue_goal_and_new_word_cap(db):
    with TestClient(api.create_app(db)) as c:
        fr = c.get("/queue", params={"lang": "fr"}).json()
        extra = c.get("/queue", params={"lang": "fr", "extra": True}).json()
    assert fr["language"] == "fr" and fr["count"] == 8
    assert {i["vocab_id"] for i in fr["items"]} <= set(FR_IDS)
    assert {i["vocab_id"] for i in extra["items"]} <= set(FR_IDS) and extra["count"]
    assert fr["goal"]["goal"] == 6 and fr["plan"]["new_cap"] == 8


@pytest.mark.parametrize("params, message", [
    ({"lang": "xx"}, "Unknown language 'xx'"),
    ({"language": "xx"}, "Unknown language 'xx'"),
    ({"lang": "fr", "language": "de"}, "disagree"),
])
def test_unknown_or_conflicting_language_is_a_clear_422(db, params, message):
    with TestClient(api.create_app(db)) as c:
        for path in ("/queue", "/grammar", "/explainers", "/sessions/abc"):
            r = c.get(path, params=params)
            assert r.status_code == 422 and message in r.text, path
        same = c.get("/queue", params={"lang": "fr", "language": "fr"})
    assert same.status_code == 200 and same.json()["language"] == "fr"


def test_answers_take_lang_in_the_body(db):
    with TestClient(api.create_app(db)) as c:
        ok = _answer(c, FR_IDS[0], "s1", lang="fr")
        wrong = _answer(c, DE_IDS[0], "s1", lang="fr")
        old_name = _answer(c, DE_IDS[0], "s1", language="de")
        clash = _answer(c, DE_IDS[1], "s1", lang="de", language="fr")
        unknown = _answer(c, DE_IDS[1], "s1", lang="xx")
        plain = _answer(c, DE_IDS[1], "s1")
    assert ok.status_code == 200 and ok.json()["goal"]["goal"] == 6
    assert wrong.status_code == 422 and "is in 'de', not 'fr'" in wrong.text
    assert old_name.status_code == 200 and plain.status_code == 200
    assert clash.status_code == 422 and unknown.status_code == 422


def test_sessions_count_the_answers_of_their_language(db):
    with TestClient(api.create_app(db)) as c:
        for vid in FR_IDS[:3]:
            assert _answer(c, vid, "mix", lang="fr").status_code == 200
        assert _answer(c, DE_IDS[0], "mix", lang="de").status_code == 200
        fr = c.get("/sessions/mix", params={"lang": "fr"}).json()
        de = c.get("/sessions/mix").json()
        none = c.get("/sessions/only-fr-later", params={"lang": "fr"})
    assert fr["attempts"] == 3 and de["attempts"] == 1
    assert none.status_code == 404
    con = storage.connect(db)
    try:
        assert sessions.session_stats(con, "mix", language="fr").attempts == 3
        assert sessions.session_stats(con, "mix").attempts == 1      # German by default
        assert sessions.last_session_delta(con, language="fr").current.attempts == 3
    finally:
        con.close()


def test_grammar_and_explainers_take_lang(db):
    with TestClient(api.create_app(db)) as c:
        fr = c.get("/grammar", params={"lang": "fr"}).json()
        de = c.get("/grammar").json()
        only_fr = c.get("/explainers", params={"lang": "fr"}).json()
        everything = c.get("/explainers").json()
    assert fr["language"] == "fr" and fr["topics"] == 0
    assert de["language"] == "de" and de["topics"] >= 1
    assert only_fr == [] and everything


@pytest.mark.parametrize("method, path, body", [
    ("post", "/reader/analyse", {"text": "Bonjour."}),
    ("post", "/reader/lookup", {"word": "chat", "sentence": "Le chat dort."}),
    ("post", "/reader/save", {"word": "chat", "sentence": "Le chat dort."}),
    ("post", "/tutor/start", {"topic": "food"}),
    ("post", "/tutor/finish", {"targets": [31], "history": [], "corrections": []}),
    ("post", "/tutor/save", {"corrections": []}),
    ("get", "/tutor/cards?ids=31", None),
])
def test_reader_and_tutor_say_clearly_they_are_german_only(db, method, path, body):
    sep = "&" if "?" in path else "?"
    with TestClient(api.create_app(db)) as c:
        r = getattr(c, method)(f"{path}{sep}lang=fr", **({"json": body} if body else {}))
    assert r.status_code == 422 and r.json()["detail"] == api.GERMAN_ONLY
    assert not any(w in api.GERMAN_ONLY.lower() for w in PUNITIVE)


def test_german_reader_and_tutor_calls_are_unchanged(db):
    with TestClient(api.create_app(db)) as c:
        plain = c.get("/tutor/cards", params={"ids": "1"})
        de = c.get("/tutor/cards", params={"ids": "1", "lang": "de"})
        finish = c.post("/tutor/finish?lang=de",
                        json={"targets": [1], "history": [], "corrections": []})
    assert plain.status_code == de.status_code == 200 and plain.json() == de.json() == []
    assert finish.status_code == 200


# ---------------------------------------------------------------------------
# Phone app
# ---------------------------------------------------------------------------

PHONE = ROOT / "phone_app"


def test_phone_app_sends_lang_and_remembers_the_choice():
    js = (PHONE / "app.js").read_text(encoding="utf-8")
    assert "ACTIVE_LANGUAGE" not in js
    assert "const LANG_KEY = 'phone.language'" in js and "localStorage.setItem(LANG_KEY, code)" in js
    for call in ("api(withLang('/queue'))", "withLang(`/queue?extra=true&n=${EXTRA_N}`)",
                 "withLang(`/sessions/${encodeURIComponent(S.sessionId)}`)", "api(withLang('/grammar'))"):
        assert call in js, call
    assert "...(S.cards ? {} : { lang: langCode() })," in js           # POST /answers
    assert "?language=" not in js


def test_phone_app_text_comes_from_the_profile():
    js = (PHONE / "app.js").read_text(encoding="utf-8")
    assert "Richtig" not in js
    assert "ui('app_correct'," in js and "ui('app_correct_slip'," in js
    assert "ui('app_type_placeholder'," in js and "LANG.accent_keys" in js and "LANG.greetings" in js
    assert "name.textContent = LANG.native_name" in js                 # the top bar


def test_phone_module_cards_are_filtered_by_language():
    js = (PHONE / "app.js").read_text(encoding="utf-8")
    assert "const links = langCode() === 'de' ? [tutorLink, trees, readerLink] : [];" in js
    assert "href: '#grammar'" in js                                    # Grammar for every language


def test_phone_app_is_called_lingua_and_the_shell_cache_is_new():
    manifest = json.loads((PHONE / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "Lingua – daily practice" and manifest["short_name"] == "Lingua"
    assert "German" not in manifest["description"]
    index = (PHONE / "index.html").read_text(encoding="utf-8")
    assert "<title>Lingua · Today</title>" in index
    for page in (PHONE / "index.html", PHONE / "reader" / "index.html", PHONE / "tutor" / "index.html"):
        assert 'name="apple-mobile-web-app-title" content="Lingua"' in page.read_text(encoding="utf-8")
    assert "localStorage.getItem('phone.language.name')" in index
    assert "const VERSION = 'v7'" in (PHONE / "sw.js").read_text(encoding="utf-8")


def test_profiles_have_the_feedback_wording(db):
    with TestClient(api.create_app(db)) as c:
        de, fr = c.get("/languages").json()
    assert (de["ui"]["app_correct"], de["ui"]["app_correct_slip"]) == ("Richtig!", "Richtig, nearly perfect")
    assert fr["ui"]["app_correct"].startswith("Exact") and fr["native_name"] == "Français"


# ---------------------------------------------------------------------------
# Streamlit
# ---------------------------------------------------------------------------

def _page(path: str, db: Path, language: str | None = None) -> AppTest:
    at = AppTest.from_file(path, default_timeout=30)
    at.session_state["db_path"] = str(db)
    if language:
        at.session_state[ui_utils.LANGUAGE_KEY] = language
    at.run()
    assert not at.exception, at.exception
    return at


def _text(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def test_latest_pipeline_source_of_a_language(db):
    con = storage.connect(db)
    try:
        con.execute("UPDATE vocab_items SET source = 'pipeline:fr-file' WHERE language = 'fr'")
        for ts, src in (("2026-12-01T10:00:00+00:00", "pipeline:fr-file"),
                        ("2026-12-02T10:00:00+00:00", "pipeline:t")):
            storage.record_import(con, ts=ts, file_path=src, file_mtime=None, file_hash=None,
                                  format="tsv", source=src, rows_read=1, inserted=1, updated=0,
                                  skipped=0)
        con.commit()
        assert storage.get_latest_pipeline_source(con) == "pipeline:t"           # unchanged
        assert storage.get_latest_pipeline_source(con, "de") == "pipeline:t"
        assert storage.get_latest_pipeline_source(con, "fr") == "pipeline:fr-file"
        assert ui_utils.auto_resolve_source(con, None, None, "fr") == ("pipeline:fr-file", None)
        con.execute("DELETE FROM imports")                                     # vocab_items fallback
        assert storage.get_latest_pipeline_source(con, "fr") == "pipeline:fr-file"
    finally:
        con.close()


def test_get_language_defaults_to_german(monkeypatch):
    import streamlit as st
    monkeypatch.setattr(st, "session_state", {})
    assert ui_utils.get_language() == "de"
    monkeypatch.setattr(st, "session_state", {ui_utils.LANGUAGE_KEY: "fr"})
    assert ui_utils.get_language() == "fr" and ui_utils.language_name() == "French"
    monkeypatch.setattr(st, "session_state", {ui_utils.LANGUAGE_KEY: "xx"})
    assert ui_utils.get_language() == "de"


def test_practice_follows_the_language_and_keeps_it_for_the_session(db):
    de = _text(_page("pages/3_Practice.py", db))
    assert "Practice · German" in de and "Daily goal: 0 / 5 today" in de

    at = _page("pages/3_Practice.py", db, "fr")
    text = _text(at)
    assert "Practice · French" in text and "Daily goal: 0 / 6 today" in text
    next(b for b in at.button if b.label.startswith("Start today")).click().run()
    assert not at.exception, at.exception
    assert at.session_state["practice_language"] == "fr"
    assert at.session_state["practice_current_item"]["id"] in FR_IDS
    at.session_state[ui_utils.LANGUAGE_KEY] = "de"            # switching mid-session changes nothing
    if at.radio:
        at.radio[0].set_value(at.radio[0].options[0])
    else:
        at.text_input[0].input("le mot")
    next(b for b in at.button if b.label.startswith("Submit")).click().run()
    assert not at.exception, at.exception
    assert "🎯 1/6" in _text(at)


def test_practice_saves_the_daily_goal_of_the_chosen_language(db):
    at = _page("pages/3_Practice.py", db, "fr")
    reviews = next(n for n in at.number_input if n.label == "Reviews per day")
    reviews.set_value(10).run()
    next(b for b in at.button if b.label == "Save daily goal").click().run()
    assert not at.exception, at.exception
    con = storage.connect(db)
    try:
        assert daily.get_settings(con, "fr").goal == 10 and daily.get_settings(con).goal == 5
    finally:
        con.close()


def test_stats_and_home_follow_the_language(db):
    con = storage.connect(db)
    for vid in FR_IDS[:2]:
        storage.record_attempt(con, vocab_id=vid, drill_type="cloze", prompt="p",
                               user_answer="x", is_correct=True, error_tags="", latency_ms=900)
    con.close()
    fr = _text(_page("pages/4_Stats.py", db, "fr"))
    de = _text(_page("pages/4_Stats.py", db))
    assert "Stats · French" in fr and "Stats · German" in de
    assert "today 2 / 6" in fr and "today 0 / 5" in de

    home_fr = _page("app.py", db, "fr")
    home_de = _page("app.py", db)
    assert "French words" in _text(home_fr) and "German words" in _text(home_de)
    assert "Today’s plan · French · all sources" in _text(home_fr)
    assert home_de.selectbox(key=ui_utils.LANGUAGE_KEY).value == "de"
    assert home_fr.selectbox(key=ui_utils.LANGUAGE_KEY).value == "fr"
