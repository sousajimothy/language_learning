"""Tests for the FastAPI queue / answer endpoints (issue #32). Temporary DBs only."""

from __future__ import annotations

import random
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, daily, drills, explainers, srs, storage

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


def test_concurrent_requests_can_use_and_close_connections_on_different_workers(client):
    # FastAPI schedules dependency setup, the handler and cleanup separately.
    routes = ["/health", "/queue", "/grammar", "/explainers"] * 2
    with ThreadPoolExecutor(max_workers=len(routes)) as workers:
        responses = list(workers.map(client.get, routes))
    assert [response.status_code for response in responses] == [200] * len(routes)


def test_queue_is_todays_plan_and_hides_answers(client):
    r = client.get("/queue", params={"seed": 1})
    assert r.status_code == 200
    q = r.json()
    assert q["date"] == srs.today().isoformat() and q["extra"] is False
    # One review ready (item 3), then the 9 new items; item 5 is not due yet.
    assert q["count"] == 10 and q["due_count"] == 1
    first = q["items"][0]
    assert first["vocab_id"] == 3 and first["due"] is True and first["box"] == 1
    assert all(not it["due"] and it["box"] is None for it in q["items"][1:])
    assert 5 not in {it["vocab_id"] for it in q["items"]}
    plan = q["plan"]
    assert plan["goal"] == 20 and plan["new_cap"] == 10
    assert plan["reviews_left"] == 1 and plan["new_left"] == 9 and plan["remaining"] == 10
    assert plan["done_for_today"] is False and plan["welcome_back"] is False
    for it in q["items"]:
        assert set(it) == {"vocab_id", "drill_type", "prompt", "choices", "due", "box", "source",
                           "help", "topic"}


def test_queue_matches_the_engine_used_by_streamlit(client, db):
    q = client.get("/queue", params={"seed": 7}).json()
    extra = client.get("/queue", params={"n": 8, "seed": 7, "extra": True}).json()
    con = storage.connect(db)
    try:
        plan = daily.today_plan(con)
        items = storage.select_practice_items(con, 8, default_pipeline_only=False, seed=7)
    finally:
        con.close()
    assert [it["vocab_id"] for it in q["items"]] == plan.item_ids
    assert q["plan"] == {**plan.as_dict()}
    assert extra["extra"] is True
    assert [it["vocab_id"] for it in extra["items"]] == [it["id"] for it in items]


def test_queue_mixes_new_items_among_reviews(db):
    # Items 1, 2 and 4 also ready: four reviews, then new items one after every two reviews.
    con = storage.connect(db)
    today = srs.today()
    for vid in (1, 2, 4):
        srs.save_state(con, srs.ReviewState(vocab_id=vid, box=1, due_date=today,
                                            introduced_on=today - timedelta(days=5)))
    con.commit()
    plan = daily.today_plan(con)
    con.close()
    with TestClient(api.create_app(db)) as c:
        items = c.get("/queue", params={"seed": 2}).json()["items"]
    assert [it["vocab_id"] for it in items] == plan.item_ids
    # Reviews have a box; box null marks a new item (issue #63).
    assert ["new" if it["box"] is None else "review" for it in items] ==         ["review", "review", "new", "review", "review", "new", "new", "new", "new", "new"]
    assert all(it["due"] == (it["box"] is not None) for it in items)


def test_finishing_todays_plan_is_done_for_today_with_optional_extra(client):
    q = client.get("/queue").json()
    for it in q["items"]:
        r = client.post("/answers", json={"vocab_id": it["vocab_id"], "drill_type": it["drill_type"],
                                          "prompt": it["prompt"], "answer": "wrong"})
        assert r.status_code == 200, r.text
    done = client.get("/queue").json()
    assert done["count"] == 0 and done["items"] == []
    assert done["plan"]["done_for_today"] is True
    assert done["plan"]["done_today"] == done["plan"]["planned_today"] == 10
    more = client.get("/queue", params={"extra": True, "n": 5}).json()
    assert more["count"] == 5 and more["extra"] is True


def test_queue_after_a_long_break_is_capped_and_gentle(tmp_path):
    path = tmp_path / "gap.db"
    con = storage.connect(path)
    storage.init_db(con)
    today = srs.today()
    long_ago = today - timedelta(days=250)
    for i in range(1, 61):
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source) "
                    "VALUES (?, ?, ?, ?, 'pipeline:t')", (i, f"Wort{i}", f"das Wort{i}", f"word {i}"))
        if i <= 50:
            srs.save_state(con, srs.ReviewState(vocab_id=i, box=i % 2, due_date=long_ago,
                                                introduced_on=long_ago - timedelta(days=10),
                                                last_reviewed=long_ago - timedelta(days=1)))
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                "VALUES (1, 'en_to_de', 'p', 1, ?)", ((long_ago - timedelta(days=1)).isoformat() + "T12:00:00+00:00",))
    con.commit()
    con.close()
    with TestClient(api.create_app(path)) as c:
        q = c.get("/queue").json()
    assert q["count"] == 20 and q["due_count"] == 20          # the goal, not 50
    assert q["plan"]["welcome_back"] is True and q["plan"]["warm_up"] == daily.WARM_UP_SIZE
    assert q["plan"]["new_left"] == 0 and q["plan"]["waiting"] == 30
    assert [it["box"] for it in q["items"][:daily.WARM_UP_SIZE]] == [1] * daily.WARM_UP_SIZE


def test_queue_filters(client):
    q = client.get("/queue", params={"source": "word_trees", "mode": "cloze"}).json()
    # aufstehen's split sentence gets the separable-verb drill in place of cloze (#38).
    assert [(it["vocab_id"], it["drill_type"]) for it in q["items"]] == [(20, "sep_verb")]
    assert q["items"][0]["prompt"].startswith("Am Wochenende ____ ich erst um zehn Uhr ____.")
    q = client.get("/queue", params={"source_prefix": "pipeline:", "mode": "articles", "n": 3}).json()
    assert q["plan"]["new_left"] == 9 - 1                       # item 20 is word_trees
    assert q["count"] == 3 and {it["drill_type"] for it in q["items"]} <= {"article", "mcq_article"}
    mcq = client.get("/queue", params={"mode": "mcq", "seed": 3}).json()["items"]
    assert mcq and all(len(it["choices"]) in (3, 4) for it in mcq)
    assert client.get("/queue", params={"source": "x", "source_prefix": "y"}).status_code == 422
    assert client.get("/queue", params={"mode": "nope"}).status_code == 422
    assert client.get("/queue", params={"n": 0}).status_code == 422


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

def test_queue_has_the_daily_streak(client, db):
    s = client.get("/queue").json()["streak"]
    assert s == {"current": 0, "longest": 0, "practiced_today": False, "last_day": None,
                 "fresh_start": False, "welcome_back": False, "freezes": 0, "freeze_cap": 2,
                 "goal_run": 0, "next_freeze_in": 3, "frozen_days": [],
                 "freeze_earned_today": False,
                 "message": "Your first answer today starts your streak."}

    # Practised yesterday (local day); today's first answer makes it 2 days.
    yesterday = srs.today() - timedelta(days=1)
    con = storage.connect(db)
    noon = datetime.combine(yesterday, time(12)).astimezone().astimezone(timezone.utc)
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, ts) "
                "VALUES (1, 'en_to_de', 'dog', 'Hund', 1, ?)", (noon.isoformat(),))
    con.commit()
    con.close()
    s = client.get("/queue").json()["streak"]
    assert (s["current"], s["practiced_today"]) == (1, False)
    assert s["message"] == "You practised yesterday — today’s practice makes it 2 days in a row."

    client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de",
                                  "prompt": "Translate to German: house", "answer": "das Haus"})
    s = client.get("/queue").json()["streak"]
    assert (s["current"], s["longest"], s["practiced_today"]) == (2, 2, True)
    assert s["last_day"] == srs.today().isoformat()


def test_queue_streak_after_a_break_is_a_welcome_back(client, db):
    con = storage.connect(db)
    for back in (9, 8, 7):
        day = datetime.combine(srs.today() - timedelta(days=back), time(12)).astimezone()
        con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, ts) "
                    "VALUES (1, 'en_to_de', 'dog', 'Hund', 1, ?)",
                    (day.astimezone(timezone.utc).isoformat(),))
    con.commit()
    con.close()
    s = client.get("/queue").json()["streak"]
    assert (s["current"], s["longest"], s["welcome_back"]) == (0, 3, True)
    assert s["message"] == "Welcome back — today starts a new streak. Longest so far: 3 days."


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


def test_health_reports_the_deployed_commit(db, monkeypatch):
    monkeypatch.setenv(api.COMMIT_ENV, "abc1234")
    with TestClient(api.create_app(db)) as c:
        assert c.get("/health").json()["commit"] == "abc1234"
    monkeypatch.delenv(api.COMMIT_ENV)
    with TestClient(api.create_app(db)) as c:
        assert c.get("/health").json()["commit"] is None


def test_db_gone_after_startup_is_503_and_never_recreated(db):
    # The Docker health check relies on /health failing; an empty new DB
    # must never appear in place of the real one.
    with TestClient(api.create_app(db)) as c:
        db.unlink()
        assert c.get("/health").status_code == 503
        assert c.get("/queue").status_code == 503
        assert c.post("/answers", json={"vocab_id": 1, "drill_type": "en_to_de",
                                        "prompt": "dog", "answer": "Hund"}).status_code == 503
    assert not db.exists()


def test_unreadable_db_is_503(db):
    with TestClient(api.create_app(db)) as c:
        db.write_bytes(b"not a sqlite file" * 100)
        assert c.get("/health").status_code == 503


def test_db_that_cannot_be_opened_is_503(db, monkeypatch):
    with TestClient(api.create_app(db)) as c:
        def _fail(_path, **kwargs):
            raise sqlite3.OperationalError("unable to open database file")
        monkeypatch.setattr(api.storage, "connect", _fail)
        assert c.get("/health").status_code == 503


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
    no_sep = set(drills.DRILL_TYPES) - {"sep_verb"}   # cloze is offered where sep_verb isn't
    for seed in range(200):
        rng = random.Random(seed)
        for item in items:
            res = drills.pick_drill_with_pool(item, items, rng, None if seed % 2 else no_sep)
            if res is None:
                continue
            drill_type, _prompt, gold, _choices, _idx = res
            seen.add(drill_type)
            assert drills.gold_answer(item, drill_type) == gold, (item["id"], drill_type)
    # Grammar exercises (#42) are covered in test_explainers.py.
    assert seen == set(drills.DRILL_TYPES) - set(explainers.DRILL_TYPES) - {"contrast"}   # own tests


def test_gold_answer_none_when_not_applicable():
    verb = {"de": "gehen", "de_mit_artikel": "gehen", "en": "to go", "notes": "Verb"}
    assert drills.gold_answer(verb, "article") is None
    assert drills.gold_answer(verb, "mcq_article") is None
    assert drills.gold_answer(verb, "cloze") is None
    with pytest.raises(ValueError):
        drills.gold_answer(verb, "bogus")


# ---------------------------------------------------------------------------
# Feedback for the phone app (issue #33)
# ---------------------------------------------------------------------------

def test_answer_has_example_sentence(client):
    out = client.post("/answers", json={"vocab_id": 20, "drill_type": "en_to_de",
                                        "prompt": "Translate to German: to get up",
                                        "answer": "aufstehen"}).json()
    assert out["example"] == {"de": "Am Wochenende stehe ich erst um zehn Uhr auf.",
                              "en": "At the weekend I get up at ten."}
    assert out["note"] is None
    # No stored example and not a sentence: no example.
    out = client.post("/answers", json={"vocab_id": 1, "drill_type": "en_to_de",
                                        "prompt": "Translate to German: dog", "answer": "der Hund"}).json()
    assert out["example"] is None


def test_typo_is_accepted_with_a_note(client, db):
    out = client.post("/answers", json={"vocab_id": 7, "drill_type": "en_to_de",
                                        "prompt": "Translate to German: table",
                                        "answer": "der Tissch"}).json()
    assert out["correct"] is True and out["error_tags"] == "typo"
    assert out["note"] == "Accepted with a small typo. Spelling: der Tisch"
    assert out["review"]["box"] == 1
    assert _rows(db, "SELECT is_correct, error_tags FROM attempts") == [(1, "typo")]


def test_umlaut_mistakes_are_flagged(client):
    base = {"vocab_id": 5, "drill_type": "en_to_de", "prompt": "Translate to German: door"}
    out = client.post("/answers", json={**base, "answer": "die Tur"}).json()
    assert out["correct"] is False and out["error_tags"] == "umlaut"
    assert out["note"] == "Watch the umlauts and ß: die Tür"
    out = client.post("/answers", json={**base, "answer": "die Tuer"}).json()
    assert out["correct"] is True and out["error_tags"] == "umlaut" and out["note"].startswith("Accepted")


def test_fetch_example_prefers_cloze_examples(db):
    con = storage.connect(db)
    try:
        storage.insert_example(con, vocab_id=1, de_sentence="Der Hund schläft.", en_sentence="")
        storage.insert_example(con, vocab_id=1, de_sentence="Ich sehe den Hund.",
                               en_sentence="I see the dog.", cloze="den Hund")
        con.commit()
        assert storage.fetch_example(con, 1) == {"de": "Ich sehe den Hund.", "en": "I see the dog."}
        assert storage.fetch_example(con, 2) is None
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Phone app shell (issue #33)
# ---------------------------------------------------------------------------

def test_root_redirects_to_the_phone_app(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/app/"
    r = client.get("/app/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert '<link rel="manifest" href="manifest.json">' in r.text


def test_manifest_is_installable(client):
    r = client.get("/app/manifest.json")
    assert r.status_code == 200
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/app/" and m["scope"] == "/app/"
    assert m["name"] and m["short_name"]
    sizes = {i["sizes"] for i in m["icons"] if "any" in i.get("purpose", "any")}
    assert {"192x192", "512x512"} <= sizes
    assert any(i.get("purpose") == "maskable" for i in m["icons"])
    for icon in m["icons"]:
        res = client.get("/app/" + icon["src"])
        assert res.status_code == 200 and res.headers["content-type"] == "image/png"


def test_service_worker_and_shell_files_are_served(client):
    sw = client.get("/app/sw.js")
    assert sw.status_code == 200
    assert sw.headers["content-type"].split(";")[0] in ("application/javascript", "text/javascript")
    # Every file the service worker pre-caches exists (a missing one breaks install).
    import re
    shell = re.search(r"const SHELL = \[(.*?)\];", sw.text, re.S).group(1)
    for path in re.findall(r"'([^']+)'", shell):
        assert client.get("/app/" + path.lstrip("./")).status_code == 200, path
    assert client.get("/app/app.js").status_code == 200
    assert client.get("/app/styles.css").headers["content-type"].startswith("text/css")


# ---------------------------------------------------------------------------
# XP and levels (issue #12)
# ---------------------------------------------------------------------------

def test_queue_has_xp_and_level(client):
    assert client.get("/queue").json()["xp"] == {
        "total": 0, "today": 0, "level": 1, "level_start": 0, "next_level_at": 500, "to_next": 500}


def test_answers_earn_xp_and_the_total_persists(client, db):
    right = client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de",
                                          "prompt": "Translate to German: house", "answer": "das Haus"})
    assert right.json()["xp"] == {"earned": 10, "bonus": False, "total": 10, "level": 1, "level_up": None}
    art = client.post("/answers", json={"vocab_id": 1, "drill_type": "article",
                                        "prompt": "Article: Hund", "answer": "der"}).json()
    assert art["correct"] is True and art["xp"]["earned"] == 12 and art["xp"]["bonus"] is True
    wrong = client.post("/answers", json={"vocab_id": 2, "drill_type": "en_to_de",
                                          "prompt": "Translate to German: cat", "answer": "Hund"}).json()
    assert wrong["xp"]["earned"] == 0 and wrong["xp"]["total"] == 22
    assert _rows(db, "SELECT xp FROM attempts ORDER BY id") == [(10,), (12,), (0,)]
    # A new app instance (another session) sees the same total.
    with TestClient(api.create_app(db)) as c2:
        q = c2.get("/queue").json()["xp"]
    assert (q["total"], q["today"], q["to_next"]) == (22, 22, 478)


def test_answer_reports_a_level_up(client, db):
    con = storage.connect(db)
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, ts, xp) "
                "VALUES (1, 'en_to_de', 'dog', 'Hund', 1, '2026-01-01T12:00:00+00:00', 495)")
    con.commit()
    con.close()
    out = client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de",
                                        "prompt": "Translate to German: house", "answer": "das Haus"}).json()
    assert out["xp"] == {"earned": 10, "bonus": False, "total": 505, "level": 2, "level_up": 2}
    nxt = client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de",
                                        "prompt": "Translate to German: house", "answer": "das Haus"}).json()
    assert nxt["xp"]["level_up"] is None


# ---------------------------------------------------------------------------
# Daily goal and streak freezes (issue #35)
# ---------------------------------------------------------------------------

def _post(client, it, answer="wrong"):
    r = client.post("/answers", json={"vocab_id": it["vocab_id"], "drill_type": it["drill_type"],
                                      "prompt": it["prompt"], "answer": answer})
    assert r.status_code == 200, r.text
    return r.json()


def test_queue_has_todays_goal_from_the_daily_goal_setting(client, db):
    g = client.get("/queue").json()["goal"]
    # Today's plan has 10 items, below the default goal of 20: the plan is the goal.
    assert g == {"date": srs.today().isoformat(), "goal": 10, "done": 0, "met": False}
    con = storage.connect(db)
    daily.set_settings(con, goal=5)
    con.close()
    assert client.get("/queue").json()["goal"]["goal"] == 5


def test_answers_report_goal_progress_and_the_moment_it_is_met(client, db):
    con = storage.connect(db)
    daily.set_settings(con, goal=5)
    con.close()
    items = client.get("/queue").json()["items"]
    outs = [_post(client, it) for it in items[:6]]            # wrong answers count too
    assert [o["goal"]["done"] for o in outs] == [1, 2, 3, 4, 5, 6]
    assert [o["goal"]["just_met"] for o in outs] == [False, False, False, False, True, False]
    assert outs[4]["goal"]["met"] and not outs[4]["goal"]["freeze_earned"]   # first goal day
    assert _rows(db, "SELECT goal, done FROM goal_days") == [(5, 5)]
    q = client.get("/queue").json()
    assert q["goal"]["met"] is True and q["streak"]["goal_run"] == 1
    assert q["streak"]["next_freeze_in"] == 2


def test_meeting_the_goal_a_third_day_in_a_row_earns_a_freeze(client, db):
    con = storage.connect(db)
    daily.set_settings(con, goal=5)
    for back in (2, 1):
        day = srs.today() - timedelta(days=back)
        con.execute("INSERT INTO goal_days (day, goal, done) VALUES (?, 5, 5)", (day.isoformat(),))
        noon = datetime.combine(day, time(12)).astimezone().astimezone(timezone.utc)
        con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                    "VALUES (1, 'en_to_de', 'p', 1, ?)", (noon.isoformat(),))
    con.commit()
    con.close()
    items = client.get("/queue").json()["items"]
    outs = [_post(client, it) for it in items[:5]]
    assert outs[-1]["goal"] == {"goal": 5, "done": 5, "met": True, "just_met": True,
                                "freeze_earned": True, "freezes": 1}
    s = client.get("/queue").json()["streak"]
    assert (s["current"], s["freezes"], s["goal_run"], s["freeze_earned_today"]) == (3, 1, 3, True)


# ---------------------------------------------------------------------------
# Session accuracy delta (issue #17)
# ---------------------------------------------------------------------------

def test_session_summary_compares_with_the_previous_session(client, db):
    items = client.get("/queue").json()["items"]

    def run(sid, k0, answers):
        for it, a in zip(items[k0:], answers):
            r = client.post("/answers", json={"vocab_id": it["vocab_id"], "drill_type": it["drill_type"],
                                              "prompt": it["prompt"], "answer": a, "session_id": sid})
            assert r.status_code == 200, r.text

    run("first-session", 0, ["wrong"] * 3)
    s = client.get("/sessions/first-session").json()
    assert s["comparable"] is True and s["accuracy"] == 0 and s["label"] == "(no prior session)"
    assert _rows(db, "SELECT DISTINCT session_id FROM attempts") == [("first-session",)]

    run("second", 3, ["wrong"] * 2)
    s = client.get("/sessions/second").json()
    assert (s["attempts"], s["comparable"], s["label"]) == (2, False, None)

    con = storage.connect(db)
    con.execute("UPDATE attempts SET ts = '2026-01-01T10:00:00+00:00' WHERE session_id = 'first-session'")
    con.commit()
    con.close()
    gold = "das Haus"
    for _ in range(3):
        client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de", "prompt": "Translate to German: house",
                                      "answer": gold, "session_id": "third"})
    s = client.get("/sessions/third").json()
    assert s == {"session_id": "third", "attempts": 3, "correct": 3, "accuracy": 100,
                 "comparable": True, "previous_accuracy": 0, "previous_attempts": 3,
                 "points": 100, "direction": "up", "label": "▲ +100%  (was 0%)"}


def test_session_errors(client):
    assert client.get("/sessions/unknown").status_code == 404
    r = client.post("/answers", json={"vocab_id": 3, "drill_type": "en_to_de", "prompt": "p",
                                      "answer": "x", "session_id": "bad id!"})
    assert r.status_code == 422
