"""
german_pipeline.xp
~~~~~~~~~~~~~~~~~~
Experience points and levels (issue #12).

Every answer earns XP once, when it is saved (``storage.record_attempt``
stores it in ``attempts.xp``), so the running total is simply
``SUM(attempts.xp)`` and survives across sessions, pages, the phone app and
the CLI.  Interrupted sessions keep the XP of the answers already given.

XP per answer
-------------
* correct (typos and ae/oe/ue/ss accepted by :mod:`grade` included): 10
* near miss (``near_miss`` tag, fuzzy 0.80–0.92): 5 (partial credit)
* any other wrong answer: 0 — XP never goes down

times a difficulty multiplier per drill type.  The issue named the drill
types of an older version; they map to today's drills as follows:

==================  =====  ===============================================
drill type          ×      why
==================  =====  ===============================================
``cloze``           1.5    recall a word inside a sentence (hardest)
``sep_verb``        1.5    type a (separable) verb in its sentence (#38)
``grammar_form``    1.5    type a grammar form in its sentence (#42)
``contrast``        1.5    type the natural form for a correction (#45)
``article``         1.2    type der/die/das from memory
``en_to_de``        1.0    type the German word
``mcq_en_to_de``    1.0    multiple choice
``mcq_article``     1.0    multiple choice
``grammar_choice``  1.0    choose between two sentences (#42)
other / unknown     1.0
==================  =====  ===============================================

Results are rounded half up (a cloze near miss is 7.5 → 8).

Levels
------
Level thresholds (total XP) are :data:`LEVEL_THRESHOLDS`: level 1 from 0,
level 2 from 500, 3 from 1 500, 4 from 3 000, 5 from 6 000.  So progress
never stalls, every further :data:`LEVEL_STEP_AFTER` XP is another level
(6 from 11 000, 7 from 16 000, …).  Tune both here.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from german_pipeline import srs

BASE_CORRECT_XP: int = 10
NEAR_MISS_XP: int = 5

#: Difficulty multiplier per drill type; anything else counts 1.0.
MULTIPLIER: dict[str, float] = {
    "cloze": 1.5,
    "sep_verb": 1.5,
    "grammar_form": 1.5,
    "contrast": 1.5,
    "article": 1.2,
    "en_to_de": 1.0,
    "mcq_en_to_de": 1.0,
    "mcq_article": 1.0,
    "grammar_choice": 1.0,
}

#: Total XP at which each level starts (index 0 = level 1).
LEVEL_THRESHOLDS: tuple[int, ...] = (0, 500, 1500, 3000, 6000)
#: XP per level after the last threshold.
LEVEL_STEP_AFTER: int = 5000


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------

def attempt_xp(drill_type: str, is_correct: bool, error_tags: Optional[str] = "") -> int:
    """XP for one answer (never negative)."""
    if is_correct:
        base = BASE_CORRECT_XP
    elif "near_miss" in (error_tags or "").split():
        base = NEAR_MISS_XP
    else:
        return 0
    return int(math.floor(base * MULTIPLIER.get(drill_type, 1.0) + 0.5))


def has_bonus(drill_type: str) -> bool:
    """True for drill types with a difficulty bonus (multiplier above 1)."""
    return MULTIPLIER.get(drill_type, 1.0) > 1.0


def level_start(level: int) -> int:
    """Total XP at which *level* (1-based) starts."""
    if level <= len(LEVEL_THRESHOLDS):
        return LEVEL_THRESHOLDS[max(level, 1) - 1]
    return LEVEL_THRESHOLDS[-1] + (level - len(LEVEL_THRESHOLDS)) * LEVEL_STEP_AFTER


def level_for(total: int) -> int:
    """Level (1-based) for a total XP."""
    total = max(0, total)
    for i, start in enumerate(LEVEL_THRESHOLDS):
        if total < start:
            return i
    beyond = total - LEVEL_THRESHOLDS[-1]
    return len(LEVEL_THRESHOLDS) + beyond // LEVEL_STEP_AFTER


def level_up(total_before: int, total_after: int) -> Optional[int]:
    """The new level when *total_after* crosses a threshold, else ``None``."""
    after = level_for(total_after)
    return after if after > level_for(total_before) else None


@dataclass(frozen=True)
class Progress:
    """Total XP, level and XP earned today."""

    total: int
    today: int = 0

    @property
    def level(self) -> int:
        return level_for(self.total)

    @property
    def level_start(self) -> int:
        return level_start(self.level)

    @property
    def next_level_at(self) -> int:
        return level_start(self.level + 1)

    @property
    def to_next(self) -> int:
        return self.next_level_at - self.total

    @property
    def level_fraction(self) -> float:
        """How far into the current level (0.0–1.0), for a progress bar."""
        span = self.next_level_at - self.level_start
        return (self.total - self.level_start) / span if span else 0.0

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "today": self.today,
            "level": self.level,
            "level_start": self.level_start,
            "next_level_at": self.next_level_at,
            "to_next": self.to_next,
        }


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _utc_iso(day: date) -> str:
    """UTC ISO timestamp of local midnight at the start of *day*."""
    local = datetime.combine(day, time.min).astimezone()
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def total_xp(con: sqlite3.Connection) -> int:
    return int(con.execute("SELECT COALESCE(SUM(xp), 0) FROM attempts").fetchone()[0])


def xp_on(con: sqlite3.Connection, day: date) -> int:
    """XP earned on the local day *day*."""
    return int(con.execute(
        "SELECT COALESCE(SUM(xp), 0) FROM attempts WHERE ts >= ? AND ts < ?",
        (_utc_iso(day), _utc_iso(day + timedelta(days=1))),
    ).fetchone()[0])


def get_progress(con: sqlite3.Connection, *, today: Optional[date] = None) -> Progress:
    """Total XP and today's XP (*today* default: the local today).  Reads only."""
    return Progress(total=total_xp(con), today=xp_on(con, today or srs.today()))


def backfill(con: sqlite3.Connection) -> int:
    """Set ``attempts.xp`` for every saved answer from the rules above.

    Used by the schema migration so answers given before XP existed count
    too.  Does not commit.  Returns the number of rows updated.
    """
    rows = con.execute("SELECT id, drill_type, is_correct, error_tags FROM attempts").fetchall()
    con.executemany(
        "UPDATE attempts SET xp = ? WHERE id = ?",
        [(attempt_xp(d, bool(c), t), i) for i, d, c, t in rows],
    )
    return len(rows)
