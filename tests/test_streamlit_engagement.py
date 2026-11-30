"""Streak, XP, daily goal and freezes in Streamlit (issue #81). Temporary DBs only."""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)   # AppTest resolves page paths from the repo root

from german_pipeline import api, daily, srs, storage, streak
import ui_utils

TODAY = date(2026, 11, 30)
D = timedelta(days=1)
PUNITIVE = ("reset", "lost", "missed", "broke", "overdue", "fail")


def _make_db(path: Path, goal: int = 5) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for i in range(1, 13):
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                    "VALUES (?, ?, ?, ?, 'Substantiv', 'pipeline:t')",
                    (i, f"Wort{i}", f"das Wort{i}", f"word{i}"))
    daily.set_settings(con, goal=goal)
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "st.db")


# ---------------------------------------------------------------------------
# Shared wording and helpers
# ---------------------------------------------------------------------------

def test_freeze_message():
    def s(practice, **kw):
        days = {TODAY + o * D for o in practice}
        return streak.compute(days, TODAY, days, **kw)
    assert streak.freeze_message(s([])) == "a streak freeze after 3 more goal days"
    assert streak.freeze_message(s([-1, 0])) == "a streak freeze after 1 more goal day"
    assert streak.freeze_message(s([-2, -1, 0])) == \
        "1 streak freeze (of 2), next after 3 more goal days"
    assert streak.freeze_message(s(range(-5, 1))) == "2 streak freezes (of 2)"


def test_engagement_matches_the_api(db):
    con = storage.connect(db)
    for vid in daily.today_plan(con).item_ids[:3]:
        storage.record_attempt(con, vocab_id=vid, drill_type="article", prompt="p",
                               user_answer="das", is_correct=True, error_tags="", latency_ms=900)
    e = ui_utils.load_engagement(con)
    con.close()
    with TestClient(api.create_app(db)) as c:
        q = c.get("/queue").json()
    assert e.streak.as_dict() == {**q["streak"]}
    assert e.progress.as_dict() == q["xp"]
    assert e.goal.as_dict() == q["goal"]
    html = ui_utils.engagement_note_html(e)
    assert "Day 1 of your streak" in html
    assert "Daily goal: 3 / 5 today" in html
    assert "a streak freeze after 3 more goal days" in html
    assert "Level 1 · 36 XP · 464 XP to Level 2 · +36 XP today" in html
    assert not any(w in html.lower() for w in PUNITIVE)


def test_fmt_and_texts():
    assert ui_utils.fmt_xp(11840) == "11 840"
    from german_pipeline import goals, xp
    assert ui_utils.goal_text(goals.GoalStatus(TODAY, 20, 20)) == "Daily goal met: 20 / 20 today"
    assert ui_utils.level_text(xp.Progress(total=1840)) == "Level 3 · 1 840 XP · 1 160 XP to Level 4"


# ---------------------------------------------------------------------------
# Pages (Streamlit AppTest)
# ---------------------------------------------------------------------------

def _page(path: str, db: Path) -> AppTest:
    at = AppTest.from_file(path, default_timeout=30)
    at.session_state["db_path"] = str(db)
    at.run()
    assert not at.exception, at.exception
    return at


def _text(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def test_practice_shows_streak_goal_and_xp_and_announces_the_goal(db):
    at = _page("pages/3_Practice.py", db)
    text = _text(at)
    assert "Your first answer today starts your streak." in text
    assert "Daily goal: 0 / 5 today" in text and "Level 1 · 0 XP" in text

    next(b for b in at.button if b.label.startswith("Start today")).click().run()
    for k in range(5):
        assert not at.exception, at.exception
        if at.radio:
            at.radio[0].set_value(at.radio[0].options[0])
        else:
            at.text_input[0].input("das Wort1")
        next(b for b in at.button if b.label.startswith("Submit")).click().run()
        assert not at.exception, at.exception
        text = _text(at)
        assert f"🎯 {k + 1}/5" in text
        if k < 4:
            assert "Daily goal reached!" not in text
            next(b for b in at.button if b.label.startswith("Next")).click().run()
    assert "🎯 Daily goal reached!" in text

    next(b for b in at.button if b.label.startswith("Next")).click().run()
    next(b for b in at.button if b.label.startswith("✕ End")).click().run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Daily goal met: 5 / 5 today" in text
    assert "Day 1 of your streak. Nice start!" in text
    # Issue #17: the 5 answers share one session id; first session, nothing to compare.
    assert "vs. last session:</b> (no prior session)" in text
    con = storage.connect(db)
    try:
        assert con.execute("SELECT COUNT(DISTINCT session_id), COUNT(*) FROM attempts "
                           "WHERE session_id IS NOT NULL").fetchone() == (1, 5)
    finally:
        con.close()
    assert not any(w in text.lower() for w in PUNITIVE)


def test_stats_has_a_streak_and_xp_section(db):
    con = storage.connect(db)
    for vid in daily.today_plan(con).item_ids[:5]:
        storage.record_attempt(con, vocab_id=vid, drill_type="cloze", prompt="p",
                               user_answer="x", is_correct=True, error_tags="", latency_ms=900)
    con.close()
    at = _page("pages/4_Stats.py", db)
    text = _text(at)
    assert "Streak &amp; XP · all sources" in text
    assert "🔥 1" in text and "Level 1" in text and "75 XP" in text
    assert "Goal days in a row" in text and "🧊 0 / 2" in text


def test_home_has_streak_level_and_goal_cards(db):
    at = _page("app.py", db)
    text = _text(at)
    assert "Streak &amp; progress" in text
    assert "Day streak" in text and "Level 1" in text and "🎯 0 / 5" in text
