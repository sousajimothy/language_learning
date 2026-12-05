"""
german_pipeline.goals
~~~~~~~~~~~~~~~~~~~~~
The daily goal and which days met it (issue #35).

The goal is the existing ``daily_review_goal`` setting (:mod:`daily`, issue
#59), not a second one.  Today's goal is that many answers from today's
plan, or the whole plan when the plan is smaller (a quiet day, or a
welcome-back day), so finishing today's plan always meets the goal:

    goal = min(daily_review_goal, planned_today)

``done`` is :attr:`daily.TodayPlan.done_today`: items answered today, from
any page, the API or the CLI (extra "keep going" items count too).

When an answer meets the goal, the day is stored in the ``goal_days`` table
(:func:`record_progress`, called by ``storage.record_attempt``).  That table
is the only stored state behind streak freezes: :mod:`streak` replays the
practice days and goal days to earn and use freezes.

Languages (issue #102): each language has its own goal (its own
``daily_review_goal``, :func:`daily.get_settings`) and its own plan, so
``goal_days`` holds one row per day *and language*.  An answer counts towards
the goal of its item's language.  For the streak a day is a goal day when the
goal was met in at least one language that day (:func:`streak.goal_days`).
Functions default to German, as before #102.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional

from german_pipeline import daily, srs, storage


@dataclass(frozen=True)
class GoalStatus:
    day: date
    goal: int
    done: int

    @property
    def met(self) -> bool:
        return self.goal > 0 and self.done >= self.goal

    def as_dict(self) -> dict:
        return {"date": self.day.isoformat(), "goal": self.goal, "done": self.done,
                "met": self.met}


def goal_for(plan: daily.TodayPlan) -> int:
    """Today's goal: the daily goal, or the whole plan when it is smaller."""
    return min(plan.goal, plan.planned_today) if plan.planned_today else plan.goal


def _has_language(con: sqlite3.Connection) -> bool:
    return "language" in {row[1] for row in con.execute("PRAGMA table_info(goal_days)")}


def status(con: sqlite3.Connection, *, today: Optional[date] = None,
           plan: Optional[daily.TodayPlan] = None,
           language: str = storage.DEFAULT_LANGUAGE) -> GoalStatus:
    """Today's goal and progress in *language* (all sources).  Reads only.
    A given *plan* must be that language's plan."""
    plan = plan or daily.today_plan(con, today=today or srs.today(), language=language)
    return GoalStatus(day=plan.today, goal=goal_for(plan), done=plan.done_today)


def met_on(con: sqlite3.Connection, day: date,
           language: Optional[str] = storage.DEFAULT_LANGUAGE) -> bool:
    """The goal of *day* in *language* is stored as met (``None``: in any
    language)."""
    if language is None or not _has_language(con):
        sql, params = "SELECT 1 FROM goal_days WHERE day = ?", (day.isoformat(),)
    else:
        sql = "SELECT 1 FROM goal_days WHERE day = ? AND language = ?"
        params = (day.isoformat(), language)
    return con.execute(sql, params).fetchone() is not None


def record_progress(con: sqlite3.Connection, *, today: Optional[date] = None,
                    language: str = storage.DEFAULT_LANGUAGE) -> GoalStatus:
    """Store *today* in ``goal_days`` once *language*'s goal is met.  Does
    not commit.

    Recording is one-way: a day that met its goal stays met even if the goal
    setting is raised later that day.
    """
    s = status(con, today=today, language=language)
    if s.met:
        met_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        if _has_language(con):
            con.execute(
                "INSERT OR IGNORE INTO goal_days (day, language, goal, done, met_at) "
                "VALUES (?, ?, ?, ?, ?)", (s.day.isoformat(), language, s.goal, s.done, met_at))
        else:
            con.execute(
                "INSERT OR IGNORE INTO goal_days (day, goal, done, met_at) VALUES (?, ?, ?, ?)",
                (s.day.isoformat(), s.goal, s.done, met_at))
    return s


def backfill(con: sqlite3.Connection) -> int:
    """Mark past days that met the goal (schema migration v4).  Does not commit.

    Today's plan of a past day cannot be rebuilt, so a past day counts as met
    when the number of different items answered that day reached the current
    daily goal setting.  Returns the number of days stored.  Only DBs from
    before #95 run it, so every day is German (the column default).
    """
    goal = daily.get_settings(con).goal
    per_day: dict[date, set[int]] = {}
    for vocab_id, ts in con.execute("SELECT vocab_id, ts FROM attempts"):
        per_day.setdefault(srs.local_date_of(ts), set()).add(vocab_id)
    rows = [(d.isoformat(), goal, len(ids), None)
            for d, ids in sorted(per_day.items()) if len(ids) >= goal]
    con.executemany(
        "INSERT OR IGNORE INTO goal_days (day, goal, done, met_at) VALUES (?, ?, ?, ?)", rows)
    return len(rows)
