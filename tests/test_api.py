"""Tests for the FastAPI queue / answer endpoints (issue #32). Temporary DBs only."""

from __future__ import annotations

import random
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, drills, srs, storage

NOUNS = [("Hund", "der Hund", "dog"), ("Katze", "die Katze", "cat"), ("Haus", "das Haus", "house"),
         ("Baum", "der Baum", "tree"), ("Tür", "die Tür", "door"), ("Buch", "das Buch", "book"),
         ("Tisch", "der Tisch", "table"), ("Lampe", "die Lampe", "lamp"), ("Auto", "das Auto", "car"),
         ("Stuhl", "der Stuhl", "chair")]


def _make_db(path: Path) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for i, (de, mit, en) in enumerate(NOUNS, start=1):
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                    "VALUES (?, ?, ?, ?, 'Substantiv', 'pipeline:t')", (i, de, mit, en))
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                "VALUES (20, 'aufstehen', 'aufstehen', 'to get up', 'Verb', 'word_trees')")
    storage.insert_example(con, vocab_id=20, de_sentence="Am Wochenende stehe ich erst um zehn Uhr auf.",
                           en_sentence="At the weekend I get up at ten.", cloze="stehe … auf")
    # Item 3 is overdue, item 5 is scheduled for later.
    today = srs.today()
    srs.save_state(con, srs.ReviewState(vocab_id=3, box=1, due_date=today - timedelta(days=2),
                                        introduced_on=today - timedelta(days=5)))
    srs.save_state(con, srs.ReviewState(vocab_id=5, box=2, due_date=today + timedelta(days=3),
                                        introduced_on=today - timedelta(days=5)))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "api.db")


@pytest.fixture
def client(db):
    with TestClient(api.create_app(db)) as c:
        yield c


def _rows(db, sql, *params):
    con = storage.connect(db)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok" and r.json()["schema_version"] == storage.SCHEMA_VERSION


def test_queue_puts_due_first_and_hides_answers(client):
    r = client.get("/queue", params={"n": 20, "seed": 1})
    assert r.status_code == 200
    q = r.json()
    assert q["date"] == srs.today().isoformat()
    assert q["count"] == 11 and q["due_count"] == 1
    first = q["items"][0]
    assert first["vocab_id"] == 3 and first["due"] is True and first["box"] == 1
    assert all(not it["due"] for it in q["items"][1:])
    by_id = {it["vocab_id"]: it for it in q["items"]}
    assert by_id[5]["box"] == 2 and by_id[1]["box"] is None
    for it in q["items"]:
        assert set(it) == {"vocab_id", "drill_type", "prompt", "choices", "due", "box", "source"}


def test_queue_matches_the_engine_used_by_streamlit(client, db):
    q = client.get("/queue", params={"n": 8, "seed": 7}).json()
    con = storage.connect(db)
    try:
        items = storage.select_practice_items(con, 8, default_pipeline_only=False, seed=7)
    finally:
        con.close()
    assert [it["vocab_id"] for it in q["items"]] == [it["id"] for it in items]


def test_queue_filters(client):
    q = client.get("/queue", params={"source": "word_trees", "mode": "cloze"}).json()
    assert [(it["vocab_id"], it["drill_type"]) for it in q["items"]] == [(20, "cloze")]
    assert q["items"][0]["prompt"].startswith("Am Wochenende ____ ich erst um zehn Uhr ____.")
    q = client.get("/queue", params={"source_prefix": "pipeline:", "mode": "articles", "n": 3}).json()
    assert q["count"] == 3 and {it["drill_type"] for it in q["items"]} <= {"article", "mcq_article"}
    mcq = client.get("/queue", params={"mode": "mcq", "seed": 3}).json()["items"]
    assert mcq and all(len(it["choices"]) in (3, 4) for it in mcq)
    assert client.get("/queue", params={"source": "x", "source_prefix": "y"}).status_code == 422
    assert client.get("/queue", params={"mode": "nope"}).status_code == 422
    assert client.get("/queue", params={"n": 0}).status_code == 422


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

def test_correct_answer_is_saved_and_moves_the_schedule(client, db):
    r = client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de",
                                      "prompt": "Translate to German: house",
                                      "answer": " das haus ", "latency_ms": 2100})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["correct"] is True and out["expected"] == "das Haus" and out["error_tags"] == ""
    assert out["review"]["box"] == 2
    assert out["review"]["due_date"] == (srs.today() + timedelta(days=3)).isoformat()
    assert out["review"]["label"] == "Box 2 · next review in 3 days"
    assert _rows(db, "SELECT vocab_id, drill_type, prompt, user_answer, is_correct, latency_ms "
                     "FROM attempts") == [
        (3, "en_to_de", "Translate to German: house", "das haus", 1, 2100)]
    assert _rows(db, "SELECT box, seen FROM review_state WHERE vocab_id = 3") == [(2, 1)]


def test_wrong_answer_resets_to_box_zero(client, db):
    out = client.post("/answers", json={"vocab_id": 5, "drill_type": "article",
                                        "prompt": "Article? ___ Tür", "answer": "der"}).json()
    assert out["correct"] is False and out["expected"] == "die" and out["error_tags"] == "article"
    assert out["review"]["box"] == 0 and out["review"]["due_date"] == srs.today().isoformat()
    assert _rows(db, "SELECT box, lapses FROM review_state WHERE vocab_id = 5") == [(0, 1)]


def test_new_item_gets_a_schedule_row(client, db):
    out = client.post("/answers", json={"vocab_id": 20, "drill_type": "cloze",
                                        "prompt": "Am Wochenende ____ ich erst um zehn Uhr ____.",
                                        "answer": "stehe auf"}).json()
    assert out["correct"] is True and out["expected"] == "stehe auf"
    assert out["review"]["box"] == 1
    assert _rows(db, "SELECT box FROM review_state WHERE vocab_id = 20") == [(1,)]


def test_mcq_answer_is_the_chosen_option(client, db):
    q = client.get("/queue", params={"mode": "mcq", "seed": 3}).json()["items"]
    it = next(i for i in q if i["drill_type"] == "mcq_en_to_de")
    con = storage.connect(db)
    try:
        gold = drills.gold_answer(storage.fetch_vocab_by_ids(con, [it["vocab_id"]])[0], "mcq_en_to_de")
    finally:
        con.close()
    wrong = next(c for c in it["choices"] if c != gold)
    bad = client.post("/answers", json={"vocab_id": it["vocab_id"], "drill_type": it["drill_type"],
                                        "prompt": it["prompt"], "answer": wrong}).json()
    assert bad["correct"] is False and bad["error_tags"] == "mcq" and bad["expected"] == gold
    good = client.post("/answers", json={"vocab_id": it["vocab_id"], "drill_type": it["drill_type"],
                                         "prompt": it["prompt"], "answer": gold}).json()
    assert good["correct"] is True


def test_answer_errors(client, db):
    base = {"drill_type": "en_to_de", "prompt": "p", "answer": "x"}
    assert client.post("/answers", json={**base, "vocab_id": 999}).status_code == 404
    r = client.post("/answers", json={**base, "vocab_id": 20, "drill_type": "article"})
    assert r.status_code == 422 and "does not apply" in r.text
    assert client.post("/answers", json={**base, "vocab_id": 1, "drill_type": "bogus"}).status_code == 422
    assert client.post("/answers", json={"vocab_id": 1, "drill_type": "en_to_de", "answer": "x"}).status_code == 422
    assert client.post("/answers", json={**base, "vocab_id": 1, "latency_ms": -5}).status_code == 422
    assert _rows(db, "SELECT COUNT(*) FROM attempts") == [(0,)]


def test_missing_db_fails_on_startup(tmp_path):
    with pytest.raises(RuntimeError, match="Database not found"):
        with TestClient(api.create_app(tmp_path / "nope.db")):
            pass


# ---------------------------------------------------------------------------
# drills.gold_answer agrees with the drill generator
# ---------------------------------------------------------------------------

def test_gold_answer_matches_pick_drill_with_pool(db):
    con = storage.connect(db)
    try:
        items = storage.select_practice_items(con, 50, default_pipeline_only=False, seed=0)
    finally:
        con.close()
    seen = set()
    for seed in range(200):
        rng = random.Random(seed)
        for item in items:
            res = drills.pick_drill_with_pool(item, items, rng)
            if res is None:
                continue
            drill_type, _prompt, gold, _choices, _idx = res
            seen.add(drill_type)
            assert drills.gold_answer(item, drill_type) == gold, (item["id"], drill_type)
    assert seen == set(drills.DRILL_TYPES)


def test_gold_answer_none_when_not_applicable():
    verb = {"de": "gehen", "de_mit_artikel": "gehen", "en": "to go", "notes": "Verb"}
    assert drills.gold_answer(verb, "article") is None
    assert drills.gold_answer(verb, "mcq_article") is None
    assert drills.gold_answer(verb, "cloze") is None
    with pytest.raises(ValueError):
        drills.gold_answer(verb, "bogus")
