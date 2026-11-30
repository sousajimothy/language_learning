"""Word-tree progress through the API (issue #36). Temporary DBs and simulated dates only."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, daily, srs, storage, streak, xp
from german_pipeline import word_tree_progress as wtp

TODAY = date(2026, 11, 30)
D = timedelta(days=1)
VERBS = ["aufstehen", "verstehen", "entstehen", "bestehen"]


def _make_db(path):
    con = storage.connect(path)
    storage.init_db(con)
    for i, w in enumerate(VERBS, start=1):
        con.execute("INSERT INTO vocab_items (id, de, en, lemma, source) VALUES (?, ?, ?, ?, 'word_trees')",
                    (i, w, f"en-{w}", w))
    con.execute("INSERT INTO vocab_items (id, de, en, lemma, source) VALUES (9, 'Hund', 'dog', 'Hund', 'pipeline:a')")
    con.commit()
    return con


@pytest.fixture
def con(tmp_path):
    c = _make_db(tmp_path / "wt.db")
    yield c
    c.close()


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "api.db"
    _make_db(path).close()
    with TestClient(api.create_app(path)) as c:
        c.db = path
        yield c


# ---------------------------------------------------------------------------
# Day numbers and format
# ---------------------------------------------------------------------------

def test_day_numbers_match_the_apps_today():
    assert wtp.day_number(date(1970, 1, 1)) == 0
    assert wtp.day_number(TODAY) == 20787
    assert wtp.from_day(wtp.day_number(TODAY)) == TODAY


def test_progress_has_only_word_tree_verbs_in_the_apps_format(con):
    srs.save_state(con, srs.ReviewState(vocab_id=1, box=2, due_date=TODAY + 3 * D,
                                        introduced_on=TODAY - 5 * D, last_reviewed=TODAY, seen=4, lapses=1))
    srs.save_state(con, srs.ReviewState(vocab_id=9, box=1, due_date=TODAY, introduced_on=TODAY))
    n = wtp.day_number(TODAY)
    assert wtp.progress(con) == {"aufstehen": {"box": 2, "due": n + 3, "intro": n - 5, "seen": 4,
                                               "lapses": 1, "last": n}}


# ---------------------------------------------------------------------------
# Answers, intro, status
# ---------------------------------------------------------------------------

def test_answers_use_the_shared_schedule_and_count_as_attempts(con):
    s = wtp.record(con, 1, kind="en-de", correct=True, prompt="to get up", answer="aufstehen",
                   latency_ms=1200, session_id="wt1", today=TODAY)
    assert (s.box, s.due_date) == (1, TODAY + D)
    s = wtp.record(con, 1, kind="cloze", correct=False, prompt="Ich ___ früh ___.", answer="verstehen",
                   session_id="wt1", today=TODAY)
    assert (s.box, s.lapses) == (0, 1)
    rows = con.execute("SELECT drill_type, is_correct, error_tags, xp, session_id FROM attempts "
                       "ORDER BY id").fetchall()
    assert rows == [("wt_en_de", 1, "", 10, "wt1"), ("wt_cloze", 0, "mcq", 0, "wt1")]
    # Today's plan counts it as a new word done today (shared schedule).
    assert daily.today_plan(con, today=TODAY).new_done == 1


def test_unknown_kind_is_refused(con):
    with pytest.raises(ValueError):
        wtp.record(con, 1, kind="typed", correct=True, prompt="p", answer="a", today=TODAY)


def test_intro_starts_a_new_verb_once(con):
    s = wtp.introduce(con, 2, today=TODAY)
    assert (s.box, s.due_date, s.introduced_on, s.seen) == (0, TODAY, TODAY, 0)
    wtp.record(con, 2, kind="de-en", correct=True, prompt="p", answer="a", today=TODAY)
    again = wtp.introduce(con, 2, today=TODAY + D)                  # no-op: already started
    assert (again.box, again.introduced_on) == (1, TODAY)


def test_status_known_learning_new(con):
    k = wtp.set_status(con, 3, "known", today=TODAY)
    assert (k.box, k.due_date) == (srs.KNOWN_BOX, TODAY + 7 * D)
    l = wtp.set_status(con, 3, "learning", today=TODAY)
    assert (l.box, l.due_date, l.introduced_on) == (0, TODAY, TODAY)
    assert wtp.set_status(con, 3, "new", today=TODAY) is None
    assert srs.get_state(con, 3) is None
    with pytest.raises(ValueError):
        wtp.set_status(con, 3, "mastered", today=TODAY)


def test_known_never_lowers_a_higher_box(con):
    srs.save_state(con, srs.ReviewState(vocab_id=4, box=5, due_date=TODAY + 30 * D, introduced_on=TODAY - 90 * D))
    assert wtp.set_status(con, 4, "known", today=TODAY).box == 5


# ---------------------------------------------------------------------------
# One-time import of browser progress
# ---------------------------------------------------------------------------

def _browser(**kw):
    n = wtp.day_number(TODAY)
    base = {
        "aufstehen": {"box": 3, "due": n + 7, "intro": n - 20, "seen": 6, "lapses": 1, "last": n},
        "verstehen": {"box": 2, "due": n + 3, "intro": n - 10, "seen": 3, "lapses": 0, "last": n - 1},
        "entstehen": {"box": 1, "due": n, "seen": 1, "lapses": 0, "last": n - 9},
        "bestehen": {"box": "x", "due": n},
        "gibtsnicht": {"box": 1, "due": n},
    }
    base.update(kw)
    return base


def test_import_merges_and_the_more_recent_review_wins(con):
    # DB: verstehen reviewed today (newer than the browser), entstehen 20 days ago (older).
    srs.save_state(con, srs.ReviewState(vocab_id=2, box=1, due_date=TODAY + D, introduced_on=TODAY - 30 * D,
                                        last_reviewed=TODAY, seen=2))
    srs.save_state(con, srs.ReviewState(vocab_id=3, box=4, due_date=TODAY + 10 * D, introduced_on=TODAY - 60 * D,
                                        last_reviewed=TODAY - 20 * D, seen=5))
    dry = wtp.import_progress(con, _browser(), dry_run=True)
    assert (dry.added, dry.updated, dry.kept) == (["aufstehen"], ["entstehen"], ["verstehen"])
    assert (dry.unknown, dry.invalid) == (["gibtsnicht"], ["bestehen"])
    assert srs.get_state(con, 1) is None                              # dry run wrote nothing
    assert srs.get_state(con, 3).box == 4

    rep = wtp.import_progress(con, _browser())
    assert rep.as_dict()["added"] == 1 and rep.as_dict()["updated"] == 1
    a = srs.get_state(con, 1)
    assert (a.box, a.due_date, a.introduced_on, a.last_reviewed, a.seen, a.lapses) == \
        (3, TODAY + 7 * D, TODAY - 20 * D, TODAY, 6, 1)
    e = srs.get_state(con, 3)
    assert (e.box, e.due_date, e.last_reviewed, e.introduced_on) == (1, TODAY, TODAY - 9 * D, TODAY - 9 * D)
    assert srs.get_state(con, 2).box == 1                              # kept the DB state
    # No answers are invented: XP and streak stay as they were.
    assert con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
    assert xp.total_xp(con) == 0 and streak.get_streak(con, today=TODAY).current == 0


def test_old_entries_without_dates_are_never_introduced_in_the_future(con):
    n = wtp.day_number(TODAY)
    wtp.import_progress(con, {"aufstehen": {"box": 3, "due": n + 4, "seen": 1, "lapses": 0}}, today=TODAY)
    s = srs.get_state(con, 1)
    assert (s.introduced_on, s.due_date, s.last_reviewed) == (TODAY, TODAY + 4 * D, None)


def test_import_twice_changes_nothing_the_second_time(con):
    wtp.import_progress(con, _browser())
    again = wtp.import_progress(con, _browser())
    assert (again.added, again.updated) == ([], [])


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def test_api_progress_answers_intro_status(client):
    p = client.get("/word-trees/progress").json()
    assert p == {"today": wtp.day_number(srs.today()), "progress": {}}

    r = client.post("/word-trees/intro", json={"word": "aufstehen"}).json()
    assert r["state"]["box"] == 0 and r["state"]["due"] == p["today"]
    r = client.post("/word-trees/answers", json={"word": "aufstehen", "kind": "en-de", "correct": True,
                                                 "prompt": "to get up", "answer": "aufstehen",
                                                 "latency_ms": 900, "session_id": "wt-s1"})
    assert r.status_code == 200, r.text
    assert r.json() == {"word": "aufstehen", "xp": 10,
                        "state": {"box": 1, "due": p["today"] + 1, "intro": p["today"], "seen": 1,
                                  "lapses": 0, "last": p["today"]}}
    r = client.post("/word-trees/status", json={"word": "verstehen", "status": "known"}).json()
    assert r["state"]["box"] == 3
    assert client.post("/word-trees/status", json={"word": "verstehen", "status": "new"}).json()["state"] is None
    assert set(client.get("/word-trees/progress").json()["progress"]) == {"aufstehen"}
    # Counts like any answer: streak, XP, session.
    q = client.get("/queue").json()
    assert q["streak"]["practiced_today"] is True and q["xp"]["total"] == 10


def test_api_errors(client):
    assert client.post("/word-trees/intro", json={"word": "gibtsnicht"}).status_code == 404
    assert client.post("/word-trees/intro", json={"word": "Hund"}).status_code == 404   # not a tree verb
    assert client.post("/word-trees/answers", json={"word": "aufstehen", "kind": "typed", "correct": True,
                                                    "prompt": "p"}).status_code == 422
    assert client.post("/word-trees/status", json={"word": "aufstehen", "status": "x"}).status_code == 422


def test_api_import_dry_run_then_import(client):
    n = wtp.day_number(srs.today())
    body = {"progress": {"aufstehen": {"box": 2, "due": n + 3, "seen": 2, "lapses": 0, "last": n - 1},
                         "gibtsnicht": {"box": 1, "due": n}}}
    dry = client.post("/word-trees/import", json={**body, "dry_run": True}).json()
    assert (dry["added"], dry["unknown"], dry["dry_run"]) == (1, ["gibtsnicht"], True)
    assert client.get("/word-trees/progress").json()["progress"] == {}
    done = client.post("/word-trees/import", json=body).json()
    assert done["added_words"] == ["aufstehen"] and done["dry_run"] is False
    assert client.get("/word-trees/progress").json()["progress"]["aufstehen"]["box"] == 2


def test_word_trees_app_is_served_inside_the_phone_app(client):
    r = client.get("/app/trees/")
    assert r.status_code == 200 and "Wortbäume" in r.text
    assert client.get("/app/trees/app.js").status_code == 200
    assert client.get("/app/trees/data.js").status_code == 200
    assert client.get("/app/").status_code == 200                        # phone app still there
