"""Tests for today's plan: daily goal, new cap, welcome back, smoothing (issue #59)."""

from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import daily, srs, storage

TODAY = date(2026, 11, 29)
MARCH = date(2026, 3, 20)


def _db():
    con = storage.connect(":memory:")
    storage.init_db(con)
    return con


def _ts(day: date, hour: int = 12) -> str:
    """UTC timestamp of a local time on *day*, as attempts store it."""
    local = datetime.combine(day, time(hour)).astimezone()
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _vocab(con, id_, source="pipeline:a"):
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, ?)",
                (id_, f"w{id_}", f"e{id_}", source))


def _scheduled(con, id_, box, due, source="pipeline:a", intro=None):
    _vocab(con, id_, source)
    srs.save_state(con, srs.ReviewState(vocab_id=id_, box=box, due_date=due,
                                        introduced_on=intro or due - timedelta(days=30),
                                        last_reviewed=due - timedelta(days=max(1, srs.INTERVALS[box]))))


def _attempt(con, vocab_id, correct, day, hour=12):
    return storage.record_attempt(
        con, vocab_id=vocab_id, drill_type="en_to_de", prompt="p", user_answer="a",
        is_correct=correct, error_tags="", latency_ms=1000, ts=_ts(day, hour), on=day,
    )


def _long_gap_db(n_due=125, n_new=30):
    """The user's situation: everything scheduled is due since March, last answer in March."""
    con = _db()
    for i in range(1, n_due + 1):
        box = i % 2                                    # boxes 0 and 1, like the real DB
        _scheduled(con, i, box, MARCH + timedelta(days=i % 10))
    for i in range(1000, 1000 + n_new):
        _vocab(con, i)
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, "
                "error_tags, latency_ms, ts) VALUES (1, 'en_to_de', 'p', 'a', 1, '', 1, ?)",
                (_ts(MARCH + timedelta(days=7)),))
    con.commit()
    return con


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_settings_defaults_and_update():
    con = _db()
    assert daily.get_settings(con) == daily.Settings(20, 10)
    s = daily.set_settings(con, goal=30)
    assert s == daily.Settings(30, 10)
    s = daily.set_settings(con, new_per_day=0)
    assert s == daily.Settings(30, 0)


def test_settings_are_clamped():
    con = _db()
    assert daily.set_settings(con, goal=0, new_per_day=999) == daily.Settings(5, 50)


def test_settings_without_table_use_defaults():
    con = sqlite_without_settings()
    assert daily.get_settings(con) == daily.Settings()


def sqlite_without_settings():
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE vocab_items (id INTEGER PRIMARY KEY, source TEXT)")
    con.execute("CREATE TABLE attempts (id INTEGER PRIMARY KEY, ts TEXT)")
    return con


def test_plan_without_review_state_table_treats_everything_as_new():
    con = sqlite_without_settings()
    for i in range(1, 15):
        con.execute("INSERT INTO vocab_items (id, source) VALUES (?, 'pipeline:a')", (i,))
    plan = daily.today_plan(con, today=TODAY)
    assert plan.review_ids == [] and len(plan.new_ids) == 10


# ---------------------------------------------------------------------------
# Long gap (the reason for #59)
# ---------------------------------------------------------------------------

def test_long_gap_shows_a_doable_plan_not_the_backlog():
    con = _long_gap_db()
    plan = daily.today_plan(con, today=TODAY)
    assert plan.welcome_back and plan.gap_days == (TODAY - (MARCH + timedelta(days=7))).days
    assert plan.reviews_left == 20                  # the goal, not 125
    assert plan.new_cap == 0 and plan.new_ids == []  # no new words on the first day back
    assert plan.waiting == 105
    assert plan.planned_today == 20 and not plan.done_for_today


def test_long_gap_backlog_is_spread_over_the_week():
    con = _long_gap_db()
    plan = daily.today_plan(con, today=TODAY)
    assert [d for d, _ in plan.forecast] == [TODAY + timedelta(days=i) for i in range(7)]
    assert [n for _, n in plan.forecast] == [20, 20, 20, 20, 20, 20, 5]
    assert max(n for _, n in plan.forecast) <= plan.goal
    # Nothing is lost: every scheduled item is in the forecast or after it.
    assert sum(n for _, n in plan.forecast) + plan.later == 125


def test_long_gap_does_not_change_stored_due_dates():
    con = _long_gap_db()
    before = con.execute("SELECT vocab_id, due_date FROM review_state ORDER BY 1").fetchall()
    daily.today_plan(con, today=TODAY)
    daily.plan_items(con, daily.today_plan(con, today=TODAY))
    assert con.execute("SELECT vocab_id, due_date FROM review_state ORDER BY 1").fetchall() == before


def test_welcome_back_starts_with_easy_items_then_most_at_risk():
    con = _long_gap_db()
    plan = daily.today_plan(con, today=TODAY)
    boxes = dict(con.execute("SELECT vocab_id, box FROM review_state").fetchall())
    warm = plan.review_ids[:daily.WARM_UP_SIZE]
    assert plan.warm_up_ids == warm
    assert all(boxes[i] == 1 for i in warm)        # highest box available
    rest = plan.review_ids[daily.WARM_UP_SIZE:]
    assert all(boxes[i] == 0 for i in rest)        # then the most at-risk: box 0


def test_warm_up_prefers_best_accuracy_within_a_box():
    con = _db()
    for i in (1, 2, 3):
        _scheduled(con, i, 1, MARCH)
    for ok in (True, True):
        con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                    "VALUES (3, 'en_to_de', 'p', ?, ?)", (int(ok), _ts(MARCH - timedelta(days=1))))
    for vid, ok in ((1, False), (2, True), (2, False)):
        con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                    "VALUES (?, 'en_to_de', 'p', ?, ?)", (vid, int(ok), _ts(MARCH - timedelta(days=1))))
    con.commit()
    plan = daily.today_plan(con, today=TODAY)
    assert plan.welcome_back
    assert plan.review_ids == [3, 2, 1]


def test_finishing_the_goal_after_a_break_is_done_for_today():
    con = _long_gap_db()
    plan = daily.today_plan(con, today=TODAY)
    for n, vid in enumerate(plan.review_ids):
        _attempt(con, vid, correct=n % 4 != 0, day=TODAY, hour=9)
    after = daily.today_plan(con, today=TODAY)
    assert after.reviews_done == 20
    assert after.done_for_today and after.remaining == 0
    assert after.welcome_back                       # still the same day back
    # The rest waits for the next days; wrong answers are not asked again today.
    assert after.waiting == 105
    assert [n for _, n in after.forecast][:2] == [0, 20]


def test_the_day_after_a_return_brings_new_items_again():
    con = _long_gap_db()
    for vid in daily.today_plan(con, today=TODAY).review_ids:
        _attempt(con, vid, correct=True, day=TODAY)
    tomorrow = daily.today_plan(con, today=TODAY + timedelta(days=1))
    assert not tomorrow.welcome_back and tomorrow.gap_days == 1
    assert tomorrow.reviews_left == 20 and tomorrow.new_left == 10


# ---------------------------------------------------------------------------
# Regular days
# ---------------------------------------------------------------------------

def _regular_db():
    con = _db()
    yesterday = TODAY - timedelta(days=1)
    _scheduled(con, 1, 0, TODAY)
    _scheduled(con, 2, 1, TODAY - timedelta(days=1))
    _scheduled(con, 3, 1, TODAY - timedelta(days=5))
    _scheduled(con, 4, 2, TODAY - timedelta(days=9))     # 3 intervals late
    _scheduled(con, 5, 3, TODAY + timedelta(days=2))
    _scheduled(con, 6, 2, TODAY, source="word_trees")
    for i in range(100, 115):
        _vocab(con, i)
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                "VALUES (5, 'en_to_de', 'p', 1, ?)", (_ts(yesterday),))
    con.commit()
    return con


def test_regular_day_plan_and_order():
    plan = daily.today_plan(_regular_db(), today=TODAY)
    assert not plan.welcome_back and plan.gap_days == 1
    # Lowest box first; within a box, most late relative to the interval.
    assert plan.review_ids == [1, 3, 2, 4, 6]
    assert plan.new_ids == list(range(114, 104, -1))    # 10 new, newest first
    assert plan.planned_today == 15 and plan.waiting == 0


def test_new_items_count_towards_the_cap():
    con = _regular_db()
    for vid in (114, 113, 112):
        _attempt(con, vid, correct=False, day=TODAY)
    plan = daily.today_plan(con, today=TODAY)
    assert plan.new_done == 3 and plan.new_left == 7
    assert 114 not in plan.review_ids                   # due again, but answered today


def test_gap_below_threshold_is_not_welcome_back():
    con = _db()
    _scheduled(con, 1, 1, TODAY - timedelta(days=3))
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                "VALUES (1, 'en_to_de', 'p', 1, ?)",
                (_ts(TODAY - timedelta(days=daily.WELCOME_BACK_GAP_DAYS - 1)),))
    con.commit()
    plan = daily.today_plan(con, today=TODAY)
    assert not plan.welcome_back and plan.warm_up_ids == []


def test_first_time_ever_is_not_welcome_back():
    con = _db()
    for i in range(1, 30):
        _vocab(con, i)
    con.commit()
    plan = daily.today_plan(con, today=TODAY)
    assert plan.gap_days is None and not plan.welcome_back
    assert plan.new_left == 10


def test_source_filter():
    con = _regular_db()
    plan = daily.today_plan(con, today=TODAY, source="word_trees")
    assert plan.review_ids == [6] and plan.new_ids == []


def test_custom_goal_and_cap():
    con = _long_gap_db()
    daily.set_settings(con, goal=50, new_per_day=0)
    plan = daily.today_plan(con, today=TODAY)
    assert plan.reviews_left == 50 and plan.waiting == 75


def test_smooth_forecast_adds_falling_due_to_waiting():
    loads, carry = daily.smooth_forecast(ready_after_today=30, falling_due=[5, 0, 40],
                                         goal=20, today_reviews=20)
    assert loads == [20, 20, 15, 20] and carry == 20


def test_lateness_is_relative_to_the_interval():
    assert daily.lateness(0, TODAY - timedelta(days=4), TODAY) == 4
    assert daily.lateness(3, TODAY - timedelta(days=14), TODAY) == 2
    assert daily.lateness(2, TODAY + timedelta(days=1), TODAY) == 0


def test_plan_items_follow_plan_order():
    con = _regular_db()
    plan = daily.today_plan(con, today=TODAY)
    items = daily.plan_items(con, plan)
    assert [i["id"] for i in items] == plan.item_ids
    assert [i["id"] for i in items if i["due"]] == plan.review_ids
    assert [i["id"] for i in items if i["new"]] == plan.new_ids
    assert not any(i["due"] and i["new"] for i in items)
    assert set(items[0]) >= {"id", "de", "de_mit_artikel", "en", "notes", "source", "examples"}


def test_as_dict_matches_the_plan():
    d = daily.today_plan(_long_gap_db(), today=TODAY).as_dict()
    assert d["remaining"] == 20 and d["reviews_left"] == 20 and d["welcome_back"] is True
    assert d["planned_today"] == d["done_today"] + d["remaining"]


# ---------------------------------------------------------------------------
# Interleaving new items with reviews (issue #63)
# ---------------------------------------------------------------------------

def test_interleave_mixes_one_new_after_every_two_reviews():
    assert daily.interleave([1, 2, 3, 4, 5], [9, 8]) == [1, 2, 9, 3, 4, 8, 5]
    assert daily.interleave([1, 2, 3, 4], [9, 8]) == [1, 2, 9, 3, 4, 8]


def test_interleave_appends_what_is_left_of_either_list():
    assert daily.interleave([1], [9, 8, 7]) == [1, 9, 8, 7]
    assert daily.interleave([1, 2, 3, 4, 5, 6, 7], [9]) == [1, 2, 9, 3, 4, 5, 6, 7]
    assert daily.interleave([1, 2, 3], [9, 8], every=1) == [1, 9, 2, 8, 3]


def test_interleave_with_only_reviews_or_only_new():
    assert daily.interleave([1, 2, 3], []) == [1, 2, 3]
    assert daily.interleave([], [9, 8]) == [9, 8]
    assert daily.interleave([], []) == []


def test_regular_day_interleaves_new_items_among_reviews():
    plan = daily.today_plan(_regular_db(), today=TODAY)
    # Reviews [1, 3, 2, 4, 6] keep their at-risk order; new items newest first.
    assert plan.item_ids == [1, 3, 114, 2, 4, 113, 6, 112,
                             111, 110, 109, 108, 107, 106, 105]
    assert sorted(plan.item_ids) == sorted(plan.review_ids + plan.new_ids)


def test_only_new_items_when_nothing_is_ready():
    con = _db()
    for i in range(1, 6):
        _vocab(con, i)
    con.commit()
    plan = daily.today_plan(con, today=TODAY)
    assert plan.review_ids == [] and plan.item_ids == [5, 4, 3, 2, 1]


def test_only_reviews_when_the_new_cap_is_zero():
    con = _regular_db()
    daily.set_settings(con, new_per_day=0)
    plan = daily.today_plan(con, today=TODAY)
    assert plan.new_ids == [] and plan.item_ids == plan.review_ids == [1, 3, 2, 4, 6]


def test_welcome_back_keeps_the_warm_up_first_and_brings_no_new_items():
    plan = daily.today_plan(_long_gap_db(), today=TODAY)
    assert plan.welcome_back and plan.new_ids == []
    assert plan.item_ids[:daily.WARM_UP_SIZE] == plan.warm_up_ids
    assert plan.item_ids == plan.review_ids


def test_warm_up_stays_first_when_new_items_are_planned():
    # item_ids never mixes new items into the warm-up, even if a plan has both.
    plan = daily.TodayPlan(
        today=TODAY, goal=20, new_cap=10, reviews_done=0, new_done=0,
        review_ids=[1, 2, 3, 4, 5], new_ids=[9, 8], waiting=0,
        welcome_back=True, gap_days=5, warm_up_ids=[1, 2],
    )
    assert plan.item_ids == [1, 2, 3, 4, 9, 5, 8]


def test_answering_in_plan_order_keeps_the_remaining_order():
    con = _regular_db()
    first = daily.today_plan(con, today=TODAY).item_ids
    for vid in first[:3]:                                # two reviews and a new item
        _attempt(con, vid, correct=True, day=TODAY)
    plan = daily.today_plan(con, today=TODAY)
    assert plan.reviews_done == 2 and plan.new_done == 1
    assert plan.item_ids == [2, 4, 113, 6, 112, 111, 110, 109, 108, 107, 106, 105]
