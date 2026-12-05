"""
german_pipeline.sessions
~~~~~~~~~~~~~~~~~~~~~~~~
Practice sessions and the accuracy change since the previous one (issue #17).

Every answer can carry a ``session_id`` (``attempts.session_id``, schema v5):
the CLI, the Streamlit Practice page and the phone app start a new id per
session (:func:`new_session_id`) and pass it to ``storage.record_attempt``.
Answers saved before v5 were grouped into sessions once by the migration
(:func:`backfill`): a gap of :data:`GAP_MINUTES` or more starts a new one.

A session's accuracy is compared with the most recent earlier session that
has at least :data:`MIN_ATTEMPTS` answers; shorter sessions are too noisy to
compare.  With a source filter only answers on items of that source count, in
both sessions.  The change is in whole percentage points of the rounded
accuracies, so "▲ +12%  (was 68%)" always adds up.

The label is factual and never scolding: a lower score reads
"▼ -8%  (was 85%)"; the UIs show it in a neutral colour (issue #59).
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from german_pipeline import storage

#: Sessions with fewer answers are not compared.
MIN_ATTEMPTS: int = 3
#: Gap between two answers that starts a new session (pre-v5 answers only).
GAP_MINUTES: int = 30


def new_session_id() -> str:
    """A new, unique session id."""
    return uuid.uuid4().hex


@dataclass(frozen=True)
class SessionStats:
    session_id: str
    attempts: int
    correct: int
    started: str                  # UTC ISO timestamp of the first answer
    first_id: int = 0             # id of the first answer (orders sessions within a second)

    @property
    def order(self) -> tuple[str, int]:
        return (self.started, self.first_id)

    @property
    def accuracy(self) -> float:
        return self.correct / self.attempts if self.attempts else 0.0

    @property
    def pct(self) -> int:
        return round(self.accuracy * 100)


@dataclass(frozen=True)
class Delta:
    """A session compared with the one before it."""

    current: SessionStats
    previous: Optional[SessionStats]

    @property
    def points(self) -> Optional[int]:
        """Change in whole percentage points; None without a previous session."""
        return None if self.previous is None else self.current.pct - self.previous.pct

    @property
    def direction(self) -> Optional[str]:
        """'up', 'down', 'same', or None without a previous session."""
        p = self.points
        if p is None:
            return None
        return "up" if p > 0 else "down" if p < 0 else "same"

    def label(self) -> str:
        """'▲ +12%  (was 68%)', '→ same as last (75%)', '▼ -8%  (was 85%)'
        or '(no prior session)'."""
        if self.previous is None:
            return "(no prior session)"
        p, was = self.points, self.previous.pct
        if p > 0:
            return f"▲ +{p}%  (was {was}%)"
        if p < 0:
            return f"▼ {p}%  (was {was}%)"
        return f"→ same as last ({was}%)"

    def as_dict(self) -> dict:
        prev = self.previous
        return {
            "session_id": self.current.session_id,
            "attempts": self.current.attempts,
            "correct": self.current.correct,
            "accuracy": self.current.pct,
            "previous_accuracy": prev.pct if prev else None,
            "previous_attempts": prev.attempts if prev else None,
            "points": self.points,
            "direction": self.direction,
            "label": self.label(),
        }


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

def _sessions(con: sqlite3.Connection, source: Optional[str], source_prefix: Optional[str],
              extra_where: str = "", params: tuple = (),
              language: str = storage.DEFAULT_LANGUAGE) -> list[SessionStats]:
    """Sessions (oldest first) over the answers that match the source filter.

    Only answers to *language*'s items count (issue #103): a session in
    French is compared with the previous French session.
    """
    frag, fparams, _ = storage.vocab_filter(con, source, source_prefix, False, language)
    rows = con.execute(
        "SELECT a.session_id, COUNT(*), SUM(a.is_correct), MIN(a.ts), MIN(a.id) "
        "FROM attempts a JOIN vocab_items v ON v.id = a.vocab_id "
        f"WHERE a.session_id IS NOT NULL AND {frag} {extra_where} "
        "GROUP BY a.session_id ORDER BY MIN(a.ts), MIN(a.id)",
        (*fparams, *params),
    ).fetchall()
    return [SessionStats(sid, n, int(c or 0), ts, fid) for sid, n, c, ts, fid in rows]


def session_stats(con: sqlite3.Connection, session_id: str, *,
                  source: Optional[str] = None,
                  source_prefix: Optional[str] = None,
                  language: str = storage.DEFAULT_LANGUAGE) -> Optional[SessionStats]:
    found = _sessions(con, source, source_prefix, "AND a.session_id = ?", (session_id,), language)
    return found[0] if found else None


def delta(con: sqlite3.Connection, session_id: str, *,
          source: Optional[str] = None,
          source_prefix: Optional[str] = None,
          language: str = storage.DEFAULT_LANGUAGE) -> Optional[Delta]:
    """This session compared with the previous one.

    ``None`` when the session has fewer than :data:`MIN_ATTEMPTS` answers
    (nothing worth comparing yet).
    """
    current = session_stats(con, session_id, source=source, source_prefix=source_prefix,
                            language=language)
    if current is None or current.attempts < MIN_ATTEMPTS:
        return None
    earlier = [s for s in _sessions(con, source, source_prefix,
                                    "AND a.session_id != ?", (session_id,), language)
               if s.order < current.order and s.attempts >= MIN_ATTEMPTS]
    return Delta(current, earlier[-1] if earlier else None)


def last_session_delta(con: sqlite3.Connection, *,
                       source: Optional[str] = None,
                       source_prefix: Optional[str] = None,
                       language: str = storage.DEFAULT_LANGUAGE) -> Optional[Delta]:
    """The most recent session with enough answers, compared with the one before."""
    full = [s for s in _sessions(con, source, source_prefix, language=language)
            if s.attempts >= MIN_ATTEMPTS]
    if not full:
        return None
    return Delta(full[-1], full[-2] if len(full) > 1 else None)


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------

def backfill(con: sqlite3.Connection) -> int:
    """Group answers without a session id into sessions by time gaps.

    Answers are taken in time order; a gap of :data:`GAP_MINUTES` or more
    starts a new session, named ``gap-<id of its first answer>``.  Does not
    commit.  Returns the number of sessions created.
    """
    rows = con.execute(
        "SELECT id, ts FROM attempts WHERE session_id IS NULL ORDER BY ts, id").fetchall()
    updates: list[tuple[str, int]] = []
    sid, prev, n = None, None, 0
    for aid, ts in rows:
        t = datetime.fromisoformat(ts)
        if t.tzinfo is None:              # naive timestamps are UTC (srs.local_date_of)
            t = t.replace(tzinfo=timezone.utc)
        if prev is None or (t - prev).total_seconds() >= GAP_MINUTES * 60:
            sid, n = f"gap-{aid}", n + 1
        updates.append((sid, aid))
        prev = t
    con.executemany("UPDATE attempts SET session_id = ? WHERE id = ?", updates)
    return n
