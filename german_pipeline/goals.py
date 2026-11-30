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
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional

from german_pipeline import daily, srs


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


def status(con: sqlite3.Connection, *, today: Optional[date] = None,
           plan: Optional[daily.TodayPlan] = None) -> GoalStatus:
    """Today's goal and progress (all sources).  Reads only."""
    plan = plan or daily.today_plan(con, today=today or srs.today())
    return GoalStatus(day=plan.today, goal=goal_for(plan), done=plan.done_today)


def met_on(con: sqlite3.Connection, day: date) -> bool:
    """The goal of *day* is stored as met."""
    return con.execute("SELECT 1 FROM goal_days WHERE day = ?",
                       (day.isoformat(),)).fetchone() is not None


def record_progress(con: sqlite3.Connection, *, today: Optional[date] = None) -> GoalStatus:
    """Store *today* in ``goal_days`` once its goal is met.  Does not commit.

    Recording is one-way: a day that met its goal stays met even if the goal
    setting is raised later that day.
    """
    s = status(con, today=today)
    if s.met:
        con.execute(
            "INSERT OR IGNORE INTO goal_days (day, goal, done, met_at) VALUES (?, ?, ?, ?)",
            (s.day.isoformat(), s.goal, s.done,
             datetime.now(timezone.utc).replace(microsecond=0).isoformat()),
        )
    return s


def backfill(con: sqlite3.Connection) -> int:
    """Mark past days that met the goal (schema migration v4).  Does not commit.

    Today's plan of a past day cannot be rebuilt, so a past day counts as met
    when the number of different items answered that day reached the current
    daily goal setting.  Returns the number of days stored.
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
