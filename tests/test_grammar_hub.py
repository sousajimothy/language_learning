"""Grammar hub: topics by language, level and group (issue #104). Temporary DBs only."""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, explainers, srs, storage

K2 = explainers.get("konjunktiv-ii")


def _topic(root: Path, folder_name: str, name: str, **fields) -> Path:
    """Write a minimal topic (JSON + HTML) into ``root/<folder_name>/``."""
    folder = root / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    data = {"slug": name.replace("_", "-"), "title": name.title(), "level": "A1", "group": "Verbs",
            "summary": "s", "page": f"{name}.html",
            "instructions": {"form": "f", "choice": "c"}, "rules": {"r": "rule"},
            "exercises": [{"id": f"{name}-1", "kind": "form", "de": "Ich {bin} hier.",
                           "en": "I am here.", "hint": "sein", "rule": "r"}]}
    data.update(fields)
    data = {k: v for k, v in data.items() if v is not None}
    (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    (folder / f"{name}.html").write_text("<html></html>", encoding="utf-8")
    return folder / f"{name}.json"


# ---------------------------------------------------------------------------
# Folders and fields
# ---------------------------------------------------------------------------

def test_konjunktiv_ii_is_a_german_b1_verbs_topic_with_the_same_identity():
    assert (K2.language, K2.level, K2.group) == ("de", "B1", "Verbs")
    assert K2.page == explainers.DIR / "de" / "konjunktiv_ii.html"
    # Slug, page URL and exercise rows are unchanged, so earlier progress carries on.
    assert K2.slug == "konjunktiv-ii" and K2.source == "explainer:konjunktiv-ii"
    assert [e.slug for e in explainers.all_explainers("de")] == ["konjunktiv-ii"]
    assert explainers.all_explainers("fr") == []


def test_topics_sort_by_level_then_known_groups_then_order(tmp_path):
    _topic(tmp_path, "de", "zeta", level="B1", group="Verbs", order=5)
    _topic(tmp_path, "de", "alpha", level="B1", group="Verbs", order=1)
    _topic(tmp_path, "de", "adj", level="B1", group="Describing things")
    _topic(tmp_path, "de", "misc", level="B1", group="Another group")
    _topic(tmp_path, "de", "nouns", level="B1", group="Nouns and articles", order=9)
    _topic(tmp_path, "de", "early", level="A1", group="Building sentences")
    _topic(tmp_path, "fr", "etre", level="A1", group="Verbs")
    reg = explainers.load_dir(tmp_path)
    assert list(reg) == ["early", "nouns", "alpha", "zeta", "adj", "misc", "etre"]
    assert reg["etre"].language == "fr" and reg["early"].language == "de"


def test_language_comes_from_the_folder(tmp_path):
    _topic(tmp_path, "fr", "sans_langue", language=None)
    assert explainers.load_dir(tmp_path)["sans-langue"].language == "fr"


@pytest.mark.parametrize("folder, fields, message", [
    ("xx", {}, "not a language code"),
    ("fr", {"language": "de"}, "folder"),
    ("de", {"level": "C1"}, "level must be one of A1, A2, B1, B2"),
    ("de", {"level": None}, "level must be one of"),
    ("de", {"group": ""}, "a group is needed"),
])
def test_bad_topics_are_refused_with_a_clear_message(tmp_path, folder, fields, message):
    _topic(tmp_path, folder, "bad", **fields)
    with pytest.raises(ValueError, match=message):
        explainers.load_dir(tmp_path)


def test_slugs_are_unique_across_languages(tmp_path):
    _topic(tmp_path, "de", "same")
    _topic(tmp_path, "fr", "same")
    with pytest.raises(ValueError, match="used twice"):
        explainers.load_dir(tmp_path)


def test_no_topic_files_outside_the_language_folders():
    assert not list(explainers.DIR.glob("*.json")) and not list(explainers.DIR.glob("*.html"))
    from german_pipeline import languages
    assert {p.parent.name for p in explainers.DIR.glob("*/*.json")} <= set(languages.codes())


# ---------------------------------------------------------------------------
# Hub and progress
# ---------------------------------------------------------------------------

@pytest.fixture
def db(tmp_path):
    path = tmp_path / "hub.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.close()
    return path


def test_hub_lists_every_level_and_marks_empty_ones(db):
    con = storage.connect(db)
    try:
        h = explainers.hub(con, "de")
    finally:
        con.close()
    assert [lv["level"] for lv in h["levels"]] == ["A1", "A2", "B1", "B2"]
    empty = [lv for lv in h["levels"] if lv["level"] != "B1"]
    assert all(lv["topics"] == 0 and lv["groups"] == [] and lv["exercises"] == 0 for lv in empty)
    b1 = h["levels"][2]
    assert b1["topics"] == 1 and [g["name"] for g in b1["groups"]] == ["Verbs"]
    assert b1["groups"][0]["topics"][0]["explainer"] is K2
    assert (h["topics"], h["exercises"], h["practised"], h["known"], h["due"]) == \
        (1, len(K2.exercises), 0, 0, 0)


def test_hub_progress_counts_practised_known_and_due(db):
    con = storage.connect(db)
    today = srs.today()
    try:
        a, b, c = (explainers.ensure_item(con, K2, ex) for ex in K2.exercises[:3])
        srs.save_state(con, srs.ReviewState(vocab_id=a, box=srs.KNOWN_BOX, due_date=today + timedelta(days=9),
                                            introduced_on=today - timedelta(days=20)))
        srs.save_state(con, srs.ReviewState(vocab_id=b, box=1, due_date=today,
                                            introduced_on=today - timedelta(days=1)))
        con.commit()                                   # c: a row without a schedule yet
        h = explainers.hub(con, "de", today)
    finally:
        con.close()
    b1 = h["levels"][2]
    topic = b1["groups"][0]["topics"][0]
    assert {k: topic[k] for k in ("practised", "known", "due")} == {"practised": 2, "known": 1, "due": 1}
    assert {k: b1[k] for k in ("practised", "known", "due")} == {"practised": 2, "known": 1, "due": 1}
    assert (h["practised"], h["known"], h["due"]) == (2, 1, 1)


def test_french_hub_is_all_coming_soon(db):
    con = storage.connect(db)
    try:
        h = explainers.hub(con, "fr")
    finally:
        con.close()
    assert h["topics"] == 0 and [lv["topics"] for lv in h["levels"]] == [0, 0, 0, 0]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def test_api_grammar_hub(db):
    with TestClient(api.create_app(db)) as c:
        de = c.get("/grammar").json()
        fr = c.get("/grammar", params={"language": "fr"}).json()
        bad = c.get("/grammar", params={"language": "xx"})
        only_fr = c.get("/explainers", params={"language": "fr"}).json()
        bad_list = c.get("/explainers", params={"language": "xx"})
        everything = c.get("/explainers").json()
    assert de["language"] == "de" and de["topics"] == 1
    assert [lv["level"] for lv in de["levels"]] == ["A1", "A2", "B1", "B2"]
    topic = de["levels"][2]["groups"][0]["topics"][0]
    assert topic["slug"] == "konjunktiv-ii" and topic["url"] == "/app/explainers/konjunktiv-ii"
    assert (topic["level"], topic["group"], topic["known"]) == ("B1", "Verbs", 0)
    assert fr["topics"] == 0 and all(lv["groups"] == [] for lv in fr["levels"])
    assert bad.status_code == 422 and bad_list.status_code == 422
    assert only_fr == [] and [e["slug"] for e in everything] == ["konjunktiv-ii"]


def test_answering_an_exercise_shows_in_the_hub(db):
    ex = next(e for e in K2.exercises if e.kind == "choice")
    with TestClient(api.create_app(db)) as c:
        r = c.post("/explainers/konjunktiv-ii/answers",
                   json={"exercise_id": ex.id, "prompt": ex.prompt, "answer": ex.sentence})
        assert r.status_code == 200 and r.json()["correct"]
        h = c.get("/grammar").json()
        page = c.get("/app/explainers/konjunktiv-ii")
    assert (h["practised"], h["levels"][2]["practised"]) == (1, 1)
    assert page.status_code == 200 and "../#grammar" in page.text


# ---------------------------------------------------------------------------
# Phone app, docs
# ---------------------------------------------------------------------------

def test_phone_home_has_one_grammar_card_and_a_hub_route():
    js = (ROOT / "phone_app" / "app.js").read_text(encoding="utf-8")
    assert "withLang('/grammar')" in js and "location.hash === '#grammar'" in js
    assert "href: '#grammar'" in js and "'Coming soon.'" in js
    assert "api('/explainers')" not in js               # no card per explainer on the home screen
    assert "const VERSION = 'v7'" in (ROOT / "phone_app" / "sw.js").read_text(encoding="utf-8")


def test_readme_says_adding_a_topic_needs_no_code():
    text = (explainers.DIR / "README.md").read_text(encoding="utf-8")
    assert "No code changes are needed" in text and "<language>/<name>.json" in text
    for field in ('"level"', '"group"', '"order"'):
        assert field in text
