"""
german_pipeline.streak
~~~~~~~~~~~~~~~~~~~~~~
Daily practice streak (issue #11).

A *practice day* is a local calendar day with at least one answer in
``attempts`` (any page, the API or the CLI).  The streak is derived from
those days, so there is no stored state and nothing to keep in sync:

* ``current`` — consecutive practice days ending today, or ending yesterday
  when today has no answer yet (the streak is still alive until today is
  over).  0 when the last practice day is older than yesterday.
* ``longest`` — the longest run of consecutive practice days ever.  It is
  kept as an achievement when a new streak starts.
* Two sessions on one day count once.

"Today" is the learner's local day (:func:`srs.today`, the same day the
daily plan uses; on the Pi the container's ``TZ`` from ``LL_TZ``), not UTC.

Wording follows the non-punitive rule of issue #59: after a gap the app says
"Welcome back — day 1 of a new streak", never "reset", "lost" or "missed".
:func:`message` is the one line shared by the API (phone app) and the CLI.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Optional

from german_pipeline import srs


@dataclass(frozen=True)
class Streak:
    """The streak as seen on *today*."""

    today: date
    current: int
    longest: int
    practiced_today: bool
    last_day: Optional[date]        # most recent practice day (today included)
    #: Practice days before the current streak exist, but not on the day
    #: before it started: this streak is a fresh start after a break.
    fresh_start: bool

    @property
    def alive_from_yesterday(self) -> bool:
        """Practised yesterday, not yet today: today's answer extends it."""
        return not self.practiced_today and self.current > 0

    @property
    def welcome_back(self) -> bool:
        """Practised before, but not yesterday or today."""
        return self.last_day is not None and self.current == 0

    def as_dict(self) -> dict:
        return {
            "current": self.current,
            "longest": self.longest,
            "practiced_today": self.practiced_today,
            "last_day": self.last_day.isoformat() if self.last_day else None,
            "fresh_start": self.fresh_start,
            "welcome_back": self.welcome_back,
            "message": message(self),
        }


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def compute(practice_days: Iterable[date], today: date) -> Streak:
    """Pure streak rule over a set of local practice days.

    Days after *today* are ignored (simulated dates in tests, clock changes).
    """
    days = sorted({d for d in practice_days if d <= today})
    if not days:
        return Streak(today, 0, 0, False, None, False)

    longest = run = 1
    for prev, cur in zip(days, days[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        longest = max(longest, run)

    last = days[-1]
    practiced_today = last == today
    if last < today - timedelta(days=1):
        current = 0
        fresh_start = False
    else:
        # `run` is the length of the run that ends at `last`.
        current = run
        fresh_start = len(days) > run
    return Streak(today, current, longest, practiced_today, last, fresh_start)


def practice_days(con: sqlite3.Connection) -> set[date]:
    """Local calendar days with at least one answer."""
    return {srs.local_date_of(ts) for (ts,) in con.execute("SELECT ts FROM attempts")}


def get_streak(con: sqlite3.Connection, *, today: Optional[date] = None) -> Streak:
    """The learner's streak on *today* (default: the local today).  Reads only."""
    return compute(practice_days(con), today or srs.today())


def message(s: Streak) -> str:
    """One friendly line about the streak (no emoji; callers add their own).

    Never mentions a lost or broken streak: a break is a welcome back.
    """
    best = f" Longest so far: {_days(s.longest)}." if s.longest >= 2 else ""
    if s.last_day is None:
        return "Your first answer today starts your streak."
    if s.welcome_back:
        return "Welcome back — today starts a new streak." + best
    if s.alive_from_yesterday:
        if s.current == 1:
            return "You practised yesterday — today’s practice makes it 2 days in a row."
        return f"{_days(s.current)} in a row — today’s practice makes it {s.current + 1}."
    # Practised today.
    if s.current == 1:
        if s.fresh_start:
            return "Welcome back — day 1 of a new streak." + best
        return "Day 1 of your streak. Nice start!"
    if s.current >= s.longest:
        return f"{_days(s.current)} in a row — your longest streak yet!"
    return f"{_days(s.current)} in a row." + best
