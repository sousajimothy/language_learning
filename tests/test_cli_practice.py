"""Tests for CLI ``practice`` on today's plan (issue #62). Temporary DBs only."""

from __future__ import annotations

import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, daily, srs, storage
from cli import app

NOUNS = [("Hund", "der Hund", "dog"), ("Katze", "die Katze", "cat"), ("Haus", "das Haus", "house"),
         ("Baum", "der Baum", "tree"), ("Tür", "die Tür", "door"), ("Buch", "das Buch", "book"),
         ("Tisch", "der Tisch", "table"), ("Lampe", "die Lampe", "lamp"), ("Auto", "das Auto", "car"),
         ("Stuhl", "der Stuhl", "chair")]
#: Wording today's plan never uses (issue #59).
PUNITIVE = re.compile(r"overdue|missed|backlog|behind", re.I)


def _make_db(path: Path) -> Path:
    """10 nouns (items 1, 2, 4 and 3 ready, item 5 later) + a word-tree verb (new)."""
    con = storage.connect(path)
    storage.init_db(con)
    for i, (de, mit, en) in enumerate(NOUNS, start=1):
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                    "VALUES (?, ?, ?, ?, 'Substantiv', 'pipeline:t')", (i, de, mit, en))
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                "VALUES (20, 'aufstehen', 'aufstehen', 'to get up', 'Verb', 'word_trees')")
    storage.insert_example(con, vocab_id=20, de_sentence="Am Wochenende stehe ich erst um zehn Uhr auf.",
                           en_sentence="At the weekend I get up at ten.", cloze="stehe … auf")
    today = srs.today()
    for vid, box, due in ((1, 1, today), (2, 0, today), (3, 1, today - timedelta(days=2)),
                          (4, 2, today), (5, 2, today + timedelta(days=3))):
        srs.save_state(con, srs.ReviewState(vocab_id=vid, box=box, due_date=due,
                                            introduced_on=today - timedelta(days=5)))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "cli.db")


def _run(db, *args, answers=50):
    r = CliRunner().invoke(app, ["practice", "--db", str(db), *args], input="\n" * answers)
    assert r.exit_code == 0, r.output
    assert not PUNITIVE.search(r.output), r.output
    return r.output


def _attempts(db, since_id=0):
    con = storage.connect(db)
    try:
        return con.execute("SELECT vocab_id, drill_type, prompt FROM attempts WHERE id > ? "
                           "ORDER BY id", (since_id,)).fetchall()
    finally:
        con.close()


def _plan(db, **kw):
    con = storage.connect(db)
    try:
        return daily.today_plan(con, **kw)
    finally:
        con.close()


def _queue(db, **params):
    with TestClient(api.create_app(db)) as c:
        return c.get("/queue", params=params).json()


def test_practice_asks_the_same_items_in_the_same_order_as_the_queue(db):
    q = _queue(db, seed=5)
    out = _run(db, "--seed", "5")
    asked = _attempts(db)
    assert [a[0] for a in asked] == [it["vocab_id"] for it in q["items"]]
    # Same seed → same drills and prompts as the API.
    assert [(a[1], a[2]) for a in asked] == [(it["drill_type"], it["prompt"]) for it in q["items"]]
    assert "Today’s plan: 4 to review · 6 new." in out
    # New words are marked, mixed in after every two reviews (issue #63).
    marked = re.findall(r"^Q(\d+)/10 .*✨ new word$", out, re.M)
    assert [int(m) for m in marked] == [3, 6, 7, 8, 9, 10]


def test_answers_count_towards_todays_plan(db):
    out = _run(db)
    assert "🎉 Done for today." in out
    plan = _plan(db)
    assert plan.done_for_today and plan.done_today == plan.planned_today == 10
    q = _queue(db)
    assert q["plan"]["done_for_today"] is True and q["items"] == []


def test_done_for_today_says_so_and_asks_nothing(db):
    _run(db)
    before = len(_attempts(db))
    out = _run(db)
    assert "🎉 Done for today. You practised 10 items today." in out
    assert "--extra" in out and "Q1/" not in out
    assert len(_attempts(db)) == before


def test_n_limits_the_session_and_says_what_is_left(db):
    first = _plan(db).item_ids
    out = _run(db, "--n", "3")
    assert [a[0] for a in _attempts(db)] == first[:3]
    assert "7 items left in today’s plan — whenever you like." in out
    # The rest of the plan continues where the session stopped.
    out = _run(db)
    assert "Today’s plan: 2 to review · 5 new · 3 done so far." in out
    assert "🎉 Done for today." in out


def test_interrupted_session_counts_only_given_answers(db):
    out = _run(db, answers=2)
    assert "Session interrupted — progress saved." in out
    assert "Score          : 0/2 correct" in out
    assert "8 items left in today’s plan" in out


def test_source_filters_the_plan_like_the_queue(db):
    q = _queue(db, source="word_trees", seed=1)
    out = _run(db, "--source", "word_trees", "--seed", "1")
    assert [a[0] for a in _attempts(db)] == [it["vocab_id"] for it in q["items"]] == [20]
    assert "Today’s plan (word_trees): 1 new." in out
    assert "Done for today" in out


def test_mode_never_skips_a_planned_item(db):
    out = _run(db, "--mode", "cloze")
    asked = _attempts(db)
    assert len(asked) == 10                       # only item 20 has a cloze
    # ... and it is a split separable verb, so it gets the sep_verb drill (#38).
    assert sum(a[1] in ("cloze", "sep_verb") for a in asked) == 1
    assert "[mode=cloze]" in out


def test_extra_keeps_the_previous_behaviour(db):
    con = storage.connect(db)
    expected = [it["id"] for it in storage.select_practice_items(con, 3, source="pipeline:t", seed=4)]
    con.close()
    out = _run(db, "--extra", "--n", "3", "--seed", "4")
    assert [a[0] for a in _attempts(db)] == expected
    assert "Practice session — 3 question(s)" in out
    assert "Today’s plan" not in out and "today’s plan" not in out


def test_extra_works_when_today_is_done(db):
    _run(db)
    before = len(_attempts(db))
    _run(db, "--extra", "--n", "2")
    assert len(_attempts(db)) == before + 2


def test_welcome_back_after_a_break(tmp_path):
    path = tmp_path / "gap.db"
    con = storage.connect(path)
    storage.init_db(con)
    long_ago = srs.today() - timedelta(days=250)
    for i in range(1, 41):
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source) "
                    "VALUES (?, ?, ?, ?, 'pipeline:t')", (i, f"Wort{i}", f"das Wort{i}", f"word {i}"))
        if i <= 30:
            srs.save_state(con, srs.ReviewState(vocab_id=i, box=i % 2, due_date=long_ago,
                                                introduced_on=long_ago - timedelta(days=10),
                                                last_reviewed=long_ago - timedelta(days=1)))
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                "VALUES (1, 'en_to_de', 'p', 1, ?)",
                ((long_ago - timedelta(days=1)).isoformat() + "T12:00:00+00:00",))
    con.commit()
    con.close()

    q = _queue(path, seed=2)
    out = _run(path, "--seed", "2")
    assert "👋 Welcome back! Today starts with a few words you know well" in out
    assert "Today’s plan: 20 to review." in out                 # the goal, not 30
    asked = _attempts(path, since_id=1)                          # 1 = the answer before the break
    assert [a[0] for a in asked] == [it["vocab_id"] for it in q["items"]]
    assert "✨ new word" not in out
    assert "👋 Welcome back! You still remembered 0 of 20." in out
    assert "🎉 Done for today." in out


def test_empty_plan_without_any_items(tmp_path):
    path = tmp_path / "empty.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.close()
    out = _run(path)
    assert "Nothing planned for today" in out and "--extra" in out


# ---------------------------------------------------------------------------
# Daily streak (issue #11)
# ---------------------------------------------------------------------------

def test_practice_shows_the_streak_before_the_first_question_and_after(db):
    out = _run(db, "--n", "2")
    first = out.index("🔥 Your first answer today starts your streak.")
    assert first < out.index("Q1/")
    assert "🔥 Day 1 of your streak. Nice start!" in out[out.index("Session complete"):]


def test_streak_line_does_not_change_the_seeded_session(db):
    q = _queue(db, seed=3)
    _run(db, "--seed", "3")
    assert [(a[1], a[2]) for a in _attempts(db)] == [(it["drill_type"], it["prompt"]) for it in q["items"]]


def test_stats_and_report_include_the_day_streak(db):
    _run(db, "--n", "1")
    for cmd in ("stats", "report"):
        r = CliRunner().invoke(app, [cmd, "--db", str(db), "--source-prefix", "pipeline:"])
        assert r.exit_code == 0, r.output
        assert "Day streak     : 1 day" in r.output


# ---------------------------------------------------------------------------
# XP and levels (issue #12)
# ---------------------------------------------------------------------------

def test_session_summary_shows_xp_even_when_every_answer_is_wrong(db):
    out = _run(db, "--n", "2")          # blank answers: wrong, 0 XP
    assert "XP earned      : +0\n" in out
    assert "Total XP       : 0  →  Level 1 🏅" in out
    assert "XP to next lvl : 500" in out
    assert "Level up" not in out


def test_correct_answers_earn_xp_and_a_level_up(db):
    con = storage.connect(db)
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, ts, xp) "
                "VALUES (1, 'en_to_de', 'dog', 'Hund', 1, '2026-01-01T12:00:00+00:00', 495)")
    con.commit()
    item = daily.plan_items(con, daily.today_plan(con))[0]
    con.close()
    # --mode translate: the first planned item is an en_to_de drill; answer it right.
    r = CliRunner().invoke(app, ["practice", "--db", str(db), "--n", "1", "--mode", "translate"],
                           input=f"{item['de_mit_artikel'] or item['de']}\n")
    assert r.exit_code == 0, r.output
    assert "XP earned      : +10\n" in r.output
    assert "Total XP       : 505  →  Level 2 🏅" in r.output
    assert "🎉 Level up!  You reached Level 2." in r.output


def test_stats_include_total_xp_and_level(db):
    _run(db, "--n", "1")
    r = CliRunner().invoke(app, ["stats", "--db", str(db), "--source-prefix", "pipeline:"])
    assert r.exit_code == 0, r.output
    assert "Total XP       : 0  (Level 1, 500 to Level 2)" in r.output


# ---------------------------------------------------------------------------
# Daily goal and streak freezes (issue #35)
# ---------------------------------------------------------------------------

def test_practice_shows_the_goal_and_says_when_it_is_reached(db):
    out = _run(db)
    # Today's plan (10 items) is below the default goal of 20, so it is the goal.
    assert "🎯 Daily goal: 0/10 today · 🧊 a streak freeze after 3 more goal days" in out
    assert out.index("🎯 Daily goal: 0/10") < out.index("Q1/")
    assert out.count("🎯 Daily goal reached!") == 1
    assert out.index("🎯 Daily goal reached!") > out.index("Q10/10")
    assert "Daily goal     : 10/10 today ✓" in out
    assert "You earned a streak freeze" not in out             # first goal day: no freeze yet


def test_goal_command_shows_and_sets_the_daily_goal(db):
    r = CliRunner().invoke(app, ["goal", "--db", str(db)])
    assert r.exit_code == 0, r.output
    assert "🎯 Daily goal: 0/10 today" in r.output
    r = CliRunner().invoke(app, ["goal", "6", "--db", str(db)])
    assert r.exit_code == 0, r.output
    assert "✅ Daily goal set to 6." in r.output and "🎯 Daily goal: 0/6 today" in r.output
    con = storage.connect(db)
    try:
        assert daily.get_settings(con).goal == 6
    finally:
        con.close()
    out = _run(db, "--n", "6")
    assert "🎯 Daily goal reached!" in out


def test_freeze_earned_on_the_third_goal_day_and_shown_in_stats(db):
    con = storage.connect(db)
    for back in (2, 1):
        day = srs.today() - timedelta(days=back)
        con.execute("INSERT INTO goal_days (day, goal, done) VALUES (?, 10, 10)", (day.isoformat(),))
        con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                    "VALUES (1, 'en_to_de', 'p', 1, ?)", (f"{day.isoformat()}T10:00:00+00:00",))
    con.commit()
    con.close()
    out = _run(db)
    assert "🧊 You earned a streak freeze (1 of 2)." in out
    r = CliRunner().invoke(app, ["stats", "--db", str(db), "--source-prefix", "pipeline:"])
    assert "Streak freezes : 1 streak freeze (of 2), next after 3 more goal days" in r.output


# ---------------------------------------------------------------------------
# Accuracy vs. the previous session (issue #17)
# ---------------------------------------------------------------------------

def test_session_summary_compares_with_the_previous_session(db):
    out = _run(db, "--n", "3")                         # blank answers: 0%
    assert "vs. last sess  : (no prior session)" in out
    sids = _rows_cli(db, "SELECT DISTINCT session_id FROM attempts")
    assert len(sids) == 1 and sids[0][0]
    out = _run(db, "--n", "2")                         # too short to compare
    assert "vs. last sess" not in out
    out = _run(db, "--n", "3")
    assert "vs. last sess  : → same as last (0%)" in out
    assert len(_rows_cli(db, "SELECT DISTINCT session_id FROM attempts")) == 3


def test_stats_and_report_show_the_last_session(db):
    _run(db, "--n", "5")                               # at least 3 pipeline answers
    for cmd in ("stats", "report"):
        r = CliRunner().invoke(app, [cmd, "--db", str(db), "--source-prefix", "pipeline:"])
        assert r.exit_code == 0, r.output
        assert "Last session   : 0%  (no prior session)" in r.output


def _rows_cli(db, sql):
    con = storage.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()
