"""Tests for the daily practice streak (issue #11). Simulated dates only."""

from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import storage, streak

TODAY = date(2026, 11, 30)
D = timedelta(days=1)


def _days(*offsets: int) -> set[date]:
    """Practice days given as offsets from TODAY (0 = today, -1 = yesterday)."""
    return {TODAY + o * D for o in offsets}


# ---------------------------------------------------------------------------
# Pure rule
# ---------------------------------------------------------------------------

def test_no_practice_yet():
    s = streak.compute(set(), TODAY)
    assert (s.current, s.longest, s.practiced_today, s.last_day) == (0, 0, False, None)
    assert not s.welcome_back and not s.fresh_start
    assert streak.message(s) == "Your first answer today starts your streak."


def test_first_ever_session_is_day_one_without_a_welcome_back():
    s = streak.compute(_days(0), TODAY)
    assert (s.current, s.longest, s.practiced_today) == (1, 1, True)
    assert not s.fresh_start
    assert streak.message(s) == "Day 1 of your streak. Nice start!"


def test_consecutive_days_increment():
    s = streak.compute(_days(-2, -1, 0), TODAY)
    assert (s.current, s.longest) == (3, 3)
    assert "longest streak yet" in streak.message(s)


def test_two_sessions_on_one_day_count_once():
    morning_and_evening = [TODAY, TODAY, TODAY - D, TODAY - D]
    assert streak.compute(morning_and_evening, TODAY).current == 2


def test_streak_stays_alive_until_today_is_over():
    s = streak.compute(_days(-3, -2, -1), TODAY)
    assert (s.current, s.practiced_today, s.alive_from_yesterday) == (3, False, True)
    assert not s.welcome_back
    assert streak.message(s) == "3 days in a row — today’s practice makes it 4."


def test_missed_day_starts_a_new_streak_gently():
    # Practised 5 days in a row, then a day off, then nothing yet today.
    s = streak.compute(_days(-6, -5, -4, -3, -2), TODAY)
    assert (s.current, s.longest, s.welcome_back) == (0, 5, True)
    msg = streak.message(s)
    assert msg == "Welcome back — today starts a new streak. Longest so far: 5 days."


def test_practice_after_a_gap_is_day_one_and_keeps_the_longest():
    s = streak.compute(_days(-10, -9, -8, -7, 0), TODAY)
    assert (s.current, s.longest, s.fresh_start, s.practiced_today) == (1, 4, True, True)
    assert streak.message(s) == "Welcome back — day 1 of a new streak. Longest so far: 4 days."


def test_longest_streak_is_preserved_across_breaks():
    s = streak.compute(_days(-20, -19, -18, -17, -16, -16, -10, -9, -1, 0), TODAY)
    assert (s.current, s.longest) == (2, 5)
    assert streak.message(s) == "2 days in a row. Longest so far: 5 days."


def test_matching_the_longest_counts_as_longest_yet():
    s = streak.compute(_days(-10, -9, -1, 0), TODAY)
    assert (s.current, s.longest) == (2, 2)
    assert "longest streak yet" in streak.message(s)


def test_future_days_are_ignored():
    assert streak.compute(_days(1, 2), TODAY).current == 0


def test_wording_is_never_punitive():
    cases = [_days(), _days(0), _days(-1), _days(-5), _days(-9, -8, -7, 0),
             _days(-9, -8, -1), _days(-3, -2, -1, 0)]
    for days in cases:
        text = streak.message(streak.compute(days, TODAY)).lower()
        for word in ("reset", "lost", "missed", "broke", "overdue", "fail"):
            assert word not in text, (days, text)


def test_as_dict_is_json_ready():
    d = streak.compute(_days(-1, 0), TODAY).as_dict()
    assert d == {"current": 2, "longest": 2, "practiced_today": True,
                 "last_day": TODAY.isoformat(), "fresh_start": False,
                 "welcome_back": False, "freezes": 0, "freeze_cap": streak.FREEZE_CAP,
                 "goal_run": 0, "next_freeze_in": streak.FREEZE_EVERY, "frozen_days": [],
                 "freeze_earned_today": False,
                 "message": "2 days in a row — your longest streak yet!"}


# ---------------------------------------------------------------------------
# From the attempts table
# ---------------------------------------------------------------------------

def _ts(day: date, hour: int) -> str:
    """UTC timestamp of a local time on *day*, as attempts store it."""
    local = datetime.combine(day, time(hour)).astimezone()
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _db_with_attempts(*local_times: tuple[date, int]):
    con = storage.connect(":memory:")
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (1, 'Hund', 'dog', 'pipeline:a')")
    for day, hour in local_times:
        storage.record_attempt(con, vocab_id=1, drill_type="en_to_de", prompt="dog",
                               user_answer="Hund", is_correct=True, error_tags="",
                               latency_ms=900, ts=_ts(day, hour), on=day)
    return con


def test_streak_from_attempts_uses_local_days():
    # Late-evening and early-morning answers fall on their own local days,
    # even where the UTC date differs.
    con = _db_with_attempts((TODAY - 2 * D, 23), (TODAY - D, 0), (TODAY - D, 23), (TODAY, 6))
    assert streak.practice_days(con) == {TODAY - 2 * D, TODAY - D, TODAY}
    s = streak.get_streak(con, today=TODAY)
    assert (s.current, s.longest, s.practiced_today) == (3, 3, True)


def test_streak_with_no_attempts():
    con = _db_with_attempts()
    assert streak.get_streak(con, today=TODAY).current == 0


def test_streak_on_a_simulated_later_day():
    con = _db_with_attempts((TODAY - D, 12), (TODAY, 12))
    later = streak.get_streak(con, today=TODAY + 3 * D)
    assert (later.current, later.longest, later.welcome_back) == (0, 2, True)
