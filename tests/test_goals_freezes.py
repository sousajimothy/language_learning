"""Tests for the daily goal and streak freezes (issue #35). Simulated dates only."""

from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import daily, goals, storage, streak

TODAY = date(2026, 11, 30)
D = timedelta(days=1)


def _d(*offsets: int) -> set[date]:
    """Days as offsets from TODAY (0 = today, -1 = yesterday)."""
    return {TODAY + o * D for o in offsets}


def _s(practice, goal=None, **kw):
    """Streak where *goal* days (default: every practice day) met the goal."""
    p = _d(*practice)
    return streak.compute(p, TODAY, p if goal is None else _d(*goal), **kw)


# ---------------------------------------------------------------------------
# Earning freezes
# ---------------------------------------------------------------------------

def test_no_goal_days_earn_no_freezes():
    s = streak.compute(_d(-9, -8, -7, -6, -5, -4, -3, -2, -1, 0), TODAY)
    assert (s.current, s.freezes, s.goal_run, s.next_freeze_in) == (10, 0, 0, 3)


def test_three_goal_days_in_a_row_earn_one_freeze():
    s = _s([-2, -1, 0])
    assert (s.freezes, s.goal_run, s.next_freeze_in, s.freeze_earned_today) == (1, 3, 3, True)
    assert _s([-3, -2, -1]).freeze_earned_today is False      # earned yesterday


def test_freezes_are_capped():
    s = _s(range(-8, 1))                                       # 9 goal days
    assert (s.freezes, s.freeze_cap, s.next_freeze_in) == (2, 2, None)
    assert s.freeze_earned_today is False                      # store already full
    assert _s(range(-8, 1), cap=5).freezes == 3


def test_a_day_below_the_goal_starts_the_count_again():
    s = _s([-4, -3, -2, -1, 0], goal=[-4, -3, -1, 0])
    assert (s.current, s.freezes, s.goal_run, s.next_freeze_in) == (5, 0, 2, 1)


def test_todays_goal_can_still_be_met():
    s = _s([-2, -1, 0], goal=[-2, -1])
    assert (s.goal_run, s.next_freeze_in) == (2, 1)


# ---------------------------------------------------------------------------
# Using freezes
# ---------------------------------------------------------------------------

def test_missed_day_uses_a_freeze_and_the_streak_survives():
    s = _s([-5, -4, -3, -1, 0])                                # -2 missed
    assert (s.current, s.freezes, s.frozen_days) == (5, 0, (TODAY - 2 * D,))
    assert not s.welcome_back and not s.fresh_start


def test_missed_day_without_a_freeze_starts_a_new_streak():
    s = _s([-4, -3, -1, 0])                                    # only 2 goal days before the gap
    assert (s.current, s.longest, s.freezes, s.fresh_start) == (2, 2, 0, True)


def test_each_missed_day_uses_one_freeze():
    six = [-9, -8, -7, -6, -5, -4]                             # earns 2 freezes
    two_missed = _s(six + [-1, 0])                             # -3 and -2 missed
    assert (two_missed.current, two_missed.freezes) == (8, 0)
    assert two_missed.frozen_days == (TODAY - 3 * D, TODAY - 2 * D)
    three_missed = _s(six + [0])                               # -3, -2, -1 missed
    assert (three_missed.current, three_missed.longest, three_missed.freezes) == (1, 6, 0)
    assert three_missed.fresh_start


def test_a_missed_day_starts_the_goal_count_again():
    s = _s([-6, -5, -4, -3, -1, 0])                            # freeze earned at -4, used at -2
    assert (s.freezes, s.goal_run, s.next_freeze_in) == (0, 2, 1)


def test_today_never_uses_a_freeze():
    s = _s([-3, -2, -1])
    assert (s.current, s.freezes, s.frozen_days, s.alive_from_yesterday) == (3, 1, (), True)


def test_freeze_covering_yesterday_keeps_the_streak_alive_today():
    s = _s([-4, -3, -2])                                       # -1 missed
    assert (s.current, s.freezes, s.alive_from_yesterday, s.frozen_yesterday) == (3, 0, True, True)
    assert streak.message(s) == "A streak freeze kept your 3 days safe — today’s practice makes it 4."


def test_practising_after_a_frozen_day_says_so_gently():
    s = _s([-5, -4, -3, -2, 0], goal=[-5, -4, -3])             # -1 missed, freeze used
    assert s.frozen_yesterday and s.current == 5
    assert streak.message(s) == "5 days in a row — your longest streak yet! A streak freeze covered yesterday."


def test_goal_days_without_practice_are_ignored():
    s = streak.compute(_d(0), TODAY, _d(-3, -2, -1, 0))
    assert (s.freezes, s.goal_run) == (0, 1)


def test_freeze_wording_is_never_punitive():
    cases = [([-4, -3, -2], None), ([-5, -4, -3, -2, 0], [-5, -4, -3]),
             ([-9, -8, -7, -6, -5, -4, 0], None), ([-5, -4, -3, -1, 0], None)]
    for practice, goal in cases:
        text = streak.message(_s(practice, goal)).lower()
        for word in ("reset", "lost", "missed", "broke", "overdue", "fail"):
            assert word not in text, (practice, text)


# ---------------------------------------------------------------------------
# Daily goal in the DB (reuses daily_review_goal)
# ---------------------------------------------------------------------------

def _ts(day: date, hour: int = 12) -> str:
    local = datetime.combine(day, time(hour)).astimezone()
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _db(n_items=30, goal=5, new_per_day=10):
    con = storage.connect(":memory:")
    storage.init_db(con)
    for i in range(1, n_items + 1):
        con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, 'pipeline:a')",
                    (i, f"w{i}", f"e{i}"))
    daily.set_settings(con, goal=goal, new_per_day=new_per_day)
    return con


def _answer(con, vocab_id, day=TODAY, correct=True):
    storage.record_attempt(con, vocab_id=vocab_id, drill_type="en_to_de", prompt="p",
                           user_answer="a", is_correct=correct, error_tags="",
                           latency_ms=900, ts=_ts(day), on=day)


def _practise(con, day, n):
    """Answer the first *n* items of *day*'s plan."""
    for vid in daily.today_plan(con, today=day).item_ids[:n]:
        _answer(con, vid, day)


def test_goal_is_the_daily_review_goal_setting():
    con = _db(goal=5)
    s = goals.status(con, today=TODAY)
    assert (s.goal, s.done, s.met) == (5, 0, False)       # plan: 10 new items, goal 5


def test_goal_is_met_after_enough_answers_and_stored_once():
    con = _db(goal=5)
    _practise(con, TODAY, 4)
    assert not goals.met_on(con, TODAY) and goals.status(con, today=TODAY).done == 4
    _practise(con, TODAY, 1)
    assert goals.met_on(con, TODAY)
    assert con.execute("SELECT goal, done FROM goal_days").fetchall() == [(5, 5)]
    _practise(con, TODAY, 3)                                # more answers: still one row
    assert con.execute("SELECT COUNT(*) FROM goal_days").fetchone()[0] == 1


def test_wrong_answers_count_towards_the_goal():
    con = _db(goal=5)
    for vid in daily.today_plan(con, today=TODAY).item_ids[:5]:
        _answer(con, vid, correct=False)
    assert goals.met_on(con, TODAY)


def test_a_small_plan_is_met_by_finishing_it():
    con = _db(n_items=3, goal=5)
    _practise(con, TODAY, 3)
    plan = daily.today_plan(con, today=TODAY)
    assert plan.done_for_today and goals.met_on(con, TODAY)
    assert con.execute("SELECT goal, done FROM goal_days").fetchall() == [(3, 3)]


def test_freeze_earned_and_used_from_real_answers():
    con = _db(n_items=60, goal=5)
    for back in (5, 4, 3):                                  # goal met three days in a row
        _practise(con, TODAY - back * D, 5)
    assert streak.get_streak(con, today=TODAY - 3 * D).freeze_earned_today
    # Nothing on day -2; a little on -1 and today.
    _practise(con, TODAY - D, 1)
    _practise(con, TODAY, 1)
    s = streak.get_streak(con, today=TODAY)
    assert (s.current, s.freezes, s.frozen_days) == (5, 0, (TODAY - 2 * D,))


_V3 = """
CREATE TABLE attempts (
    id INTEGER PRIMARY KEY, vocab_id INTEGER NOT NULL, drill_type TEXT NOT NULL,
    prompt TEXT NOT NULL, user_answer TEXT, is_correct INTEGER NOT NULL,
    error_tags TEXT, latency_ms INTEGER, ts TEXT NOT NULL, xp INTEGER NOT NULL DEFAULT 0
);
"""


def test_migration_v4_marks_past_days_that_met_the_goal(tmp_path):
    path = tmp_path / "v3.db"
    con = sqlite3.connect(str(path))
    con.executescript(storage._DDL_VOCAB_ITEMS + _V3 + storage.DDL_SETTINGS)
    con.executemany("INSERT INTO vocab_items (id, de, en, source) VALUES (?, 'w', 'e', 'pipeline:a')",
                    [(i,) for i in range(1, 31)])
    con.execute("INSERT INTO settings VALUES ('daily_review_goal', '5')")
    rows = []
    for back, n in ((3, 5), (2, 4), (1, 7)):                # day -2: 4 different items
        day = TODAY - back * D
        rows += [(vid, _ts(day)) for vid in range(1, n + 1)]
    rows.append((1, _ts(TODAY - 2 * D)))                    # repeats don't count twice
    con.executemany("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                    "VALUES (?, 'en_to_de', 'p', 1, ?)", rows)
    con.execute("PRAGMA user_version = 3")
    con.commit()
    con.close()

    con = storage.connect(path)
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION == 4
    assert con.execute("SELECT day, goal, done, met_at FROM goal_days ORDER BY day").fetchall() == [
        ((TODAY - 3 * D).isoformat(), 5, 5, None), ((TODAY - D).isoformat(), 5, 7, None)]
