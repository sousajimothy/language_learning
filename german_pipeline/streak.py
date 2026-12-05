"""
german_pipeline.streak
~~~~~~~~~~~~~~~~~~~~~~
Daily practice streak (issue #11) with streak freezes (issue #35).

A *practice day* is a local calendar day with at least one answer in
``attempts`` (any page, the API or the CLI).  A *goal day* is a practice day
on which the daily goal was met (``goal_days`` table, see
:mod:`german_pipeline.goals`).  The streak is replayed day by day from those
two sets, so the only stored state is which days met the goal:

* ``current`` — practice days in the current streak.  It ends today, or
  yesterday when today has no answer yet (the streak is still alive until
  today is over).  0 once a day without practice was not covered.
* ``longest`` — the longest streak ever.  It is kept as an achievement when
  a new streak starts.
* Two sessions on one day count once.

Languages (issue #102)
----------------------
Practice in any language counts: a practice day is a day with an answer in
any language, and a goal day is a day on which the daily goal was met in at
least one language (each language has its own goal, :mod:`goals`).  XP and
the level are shared too (:mod:`xp`).

Streak freezes (issue #35)
--------------------------
* Meeting the daily goal :data:`FREEZE_EVERY` days in a row earns one
  freeze, up to :data:`FREEZE_CAP` in store.  A day without practice (or a
  practice day below the goal) starts the count again.
* A past day without any practice uses one freeze automatically, if the
  streak is running and a freeze is in store.  The streak survives; the
  frozen day is not counted as a practice day.  Several missed days use
  several freezes.  Today never uses a freeze: it is not over yet.
* Without goal days no freezes are earned, and the streak is the plain
  run of practice days from issue #11.

"Today" is the learner's local day (:func:`srs.today`, the same day the
daily plan uses; on the Pi the container's ``TZ`` from ``LL_TZ``), not UTC.

Wording follows the non-punitive rule of issue #59: after a gap the app says
"Welcome back — day 1 of a new streak", never "reset", "lost" or "missed".
:func:`message` is the one line shared by the API (phone app) and the CLI.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable, Optional

from german_pipeline import srs

#: Goal days in a row that earn one streak freeze.
FREEZE_EVERY: int = 3
#: Most streak freezes kept in store.
FREEZE_CAP: int = 2

_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Streak:
    """The streak as seen on *today*."""

    today: date
    current: int
    longest: int
    practiced_today: bool
    last_day: Optional[date]        # most recent practice day (today included)
    #: Practice days before the current streak exist: this streak is a fresh
    #: start after a break.
    fresh_start: bool
    freezes: int = 0                # in store now
    freeze_cap: int = FREEZE_CAP
    #: Goal days in a row, ending today (or yesterday if today's goal is not met yet).
    goal_run: int = 0
    #: Goal days still needed for the next freeze; None when the store is full.
    next_freeze_in: Optional[int] = FREEZE_EVERY
    #: Days in the current streak that a freeze covered.
    frozen_days: tuple[date, ...] = field(default=())
    #: A freeze was earned by meeting today's goal.
    freeze_earned_today: bool = False

    @property
    def alive_from_yesterday(self) -> bool:
        """Not practised yet today, but the streak runs into yesterday."""
        return not self.practiced_today and self.current > 0

    @property
    def welcome_back(self) -> bool:
        """Practised before, but the streak no longer runs."""
        return self.last_day is not None and self.current == 0

    @property
    def frozen_yesterday(self) -> bool:
        return (self.today - _DAY) in self.frozen_days

    def as_dict(self) -> dict:
        return {
            "current": self.current,
            "longest": self.longest,
            "practiced_today": self.practiced_today,
            "last_day": self.last_day.isoformat() if self.last_day else None,
            "fresh_start": self.fresh_start,
            "welcome_back": self.welcome_back,
            "freezes": self.freezes,
            "freeze_cap": self.freeze_cap,
            "goal_run": self.goal_run,
            "next_freeze_in": self.next_freeze_in,
            "frozen_days": [d.isoformat() for d in self.frozen_days],
            "freeze_earned_today": self.freeze_earned_today,
            "message": message(self),
        }


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def compute(
    practice_days: Iterable[date],
    today: date,
    goal_days: Iterable[date] = (),
    *,
    every: int = FREEZE_EVERY,
    cap: int = FREEZE_CAP,
) -> Streak:
    """Pure streak rule: replay every day from the first practice day to *today*.

    Days after *today* are ignored (simulated dates in tests, clock changes).
    Goal days only count when they are also practice days.
    """
    practice = {d for d in practice_days if d <= today}
    if not practice:
        return Streak(today, 0, 0, False, None, False, freeze_cap=cap,
                      next_freeze_in=every if cap > 0 else None)
    goals = {d for d in goal_days if d in practice}
    every = max(1, every)

    streak = longest = freezes = goal_run = 0
    start: Optional[date] = None
    frozen: list[date] = []
    earned_today = False
    day = min(practice)
    while day <= today:
        if day in practice:
            if streak == 0:
                start, frozen = day, []
            streak += 1
            longest = max(longest, streak)
            if day in goals:
                goal_run += 1
                if goal_run % every == 0 and freezes < cap:
                    freezes += 1
                    earned_today = day == today
            elif day != today:      # today's goal may still be met
                goal_run = 0
        elif day != today:
            goal_run = 0
            if streak and freezes:
                freezes -= 1
                frozen.append(day)
            else:
                streak, frozen = 0, []
        day += _DAY

    last = max(practice)
    return Streak(
        today=today,
        current=streak,
        longest=longest,
        practiced_today=today in practice,
        last_day=last,
        fresh_start=bool(streak) and start is not None and min(practice) < start,
        freezes=freezes,
        freeze_cap=cap,
        goal_run=goal_run,
        next_freeze_in=None if freezes >= cap else every - goal_run % every,
        frozen_days=tuple(frozen),
        freeze_earned_today=earned_today,
    )


def practice_days(con: sqlite3.Connection) -> set[date]:
    """Local calendar days with at least one answer."""
    return {srs.local_date_of(ts) for (ts,) in con.execute("SELECT ts FROM attempts")}


def goal_days(con: sqlite3.Connection) -> set[date]:
    """Local days on which the daily goal was met in at least one language
    (empty before migration v4)."""
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='goal_days'"
                   ).fetchone() is None:
        return set()
    return {date.fromisoformat(d) for (d,) in con.execute("SELECT DISTINCT day FROM goal_days")}


def get_streak(con: sqlite3.Connection, *, today: Optional[date] = None) -> Streak:
    """The learner's streak on *today* (default: the local today).  Reads only."""
    return compute(practice_days(con), today or srs.today(), goal_days(con))


def freeze_message(s: Streak) -> str:
    """The freezes in store, or when the next one comes (no emoji).

    '1 streak freeze (of 2), next after 2 more goal days' or
    'a streak freeze after 3 more goal days'.  Shared by Streamlit and the CLI.
    """
    def goal_days(n: int) -> str:
        return f"{n} more goal day{'s' if n != 1 else ''}"

    if s.freezes:
        have = f"{s.freezes} streak freeze{'s' if s.freezes != 1 else ''} (of {s.freeze_cap})"
        return have if s.next_freeze_in is None else f"{have}, next after {goal_days(s.next_freeze_in)}"
    return f"a streak freeze after {goal_days(s.next_freeze_in or 0)}"


def message(s: Streak) -> str:
    """One friendly line about the streak (no emoji; callers add their own).

    Never mentions a lost or broken streak: a break is a welcome back, and a
    freeze "kept the streak safe".
    """
    best = f" Longest so far: {_days(s.longest)}." if s.longest >= 2 else ""
    if s.last_day is None:
        return "Your first answer today starts your streak."
    if s.welcome_back:
        return "Welcome back — today starts a new streak." + best
    if s.alive_from_yesterday:
        if s.frozen_yesterday:
            return (f"A streak freeze kept your {_days(s.current)} safe — "
                    f"today’s practice makes it {s.current + 1}.")
        if s.current == 1:
            return "You practised yesterday — today’s practice makes it 2 days in a row."
        return f"{_days(s.current)} in a row — today’s practice makes it {s.current + 1}."
    # Practised today.
    covered = " A streak freeze covered yesterday." if s.frozen_yesterday else ""
    if s.current == 1:
        if s.fresh_start:
            return "Welcome back — day 1 of a new streak." + best
        return "Day 1 of your streak. Nice start!"
    if s.current >= s.longest:
        return f"{_days(s.current)} in a row — your longest streak yet!" + covered
    return f"{_days(s.current)} in a row." + (covered or best)
