"""
german_pipeline.srs
~~~~~~~~~~~~~~~~~~~
Spaced-repetition schedule (Leitner boxes) stored in SQLite (issue #29).

The rules mirror the word-trees app (``word_trees/app.js``) so both feel the
same:

* Box 0 is (re)learning and due today.  Intervals per box are
  ``INTERVALS = [0, 1, 3, 7, 16, 35, 80]`` days, so a correct answer moves an
  item from box *b* to *b + 1* and schedules it ``INTERVALS[b + 1]`` days out.
* Only a correct answer on a **new or due** item moves it up.  Extra correct
  answers on an item that is not due yet change nothing but ``seen`` /
  ``last_reviewed`` — practising the same word repeatedly can't inflate its
  interval.
* A wrong answer (near misses included) resets the item to box 0, due today.
  ``lapses`` counts how often an item fell out of a box above 0.
* An item counts as "known" once it reaches ``KNOWN_BOX`` (it survived a
  7-day gap).

Dates are local calendar days stored as ISO ``YYYY-MM-DD`` strings (the
word-trees app uses local day numbers; ``date.toordinal()`` converts if a
future sync needs them).  Items with no ``review_state`` row are *new*.

The pure rule (:func:`apply_answer`) has no I/O so it is easy to test; the
DB helpers below take a plain ``sqlite3.Connection`` and never commit — the
caller owns the transaction (see ``storage.record_attempt``).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Optional

#: Days until the next review, per box (index = box).  Same as word_trees/app.js.
INTERVALS: tuple[int, ...] = (0, 1, 3, 7, 16, 35, 80)
MAX_BOX: int = len(INTERVALS) - 1
#: An item is "known" from this box on (it survived a 7-day gap).
KNOWN_BOX: int = 3


@dataclass(frozen=True)
class ReviewState:
    """Review state of one vocab item (one ``review_state`` row)."""

    vocab_id: int
    box: int
    due_date: date
    introduced_on: date
    last_reviewed: Optional[date] = None
    seen: int = 0
    lapses: int = 0

    def is_due(self, today: date) -> bool:
        return self.due_date <= today

    @property
    def status(self) -> str:
        """'learning' or 'known' (items without a state are 'new')."""
        return "known" if self.box >= KNOWN_BOX else "learning"


def today() -> date:
    """Today's local calendar date (the schedule's unit of time)."""
    return date.today()


def interval_days(box: int, latency_ms: Optional[float] = None) -> int:
    """Days until the next review for an item that just reached *box*.

    *latency_ms* is the response time of the correct answer that moved the
    item up.  It is not used yet: this is the single place where it could
    shorten intervals later.

    TODO(srs-latency): modulate here using ``german_pipeline.latency.tier``:
    fast (<3s) -> full interval, slow (>=8s) -> 0.8x (round, minimum 1 day).
    """
    return INTERVALS[box]


def apply_answer(
    state: Optional[ReviewState],
    vocab_id: int,
    correct: bool,
    on: date,
    latency_ms: Optional[float] = None,
) -> ReviewState:
    """Return the new review state after one answer given on day *on*.

    *state* is ``None`` for a new item (first answer ever).  Pure function:
    nothing is read from or written to the DB.
    """
    if state is None:
        state = ReviewState(vocab_id=vocab_id, box=0, due_date=on, introduced_on=on)

    seen = state.seen + 1
    if not correct:
        lapses = state.lapses + (1 if state.box > 0 else 0)
        return replace(state, box=0, due_date=on, last_reviewed=on,
                       seen=seen, lapses=lapses)

    if state.is_due(on):
        box = min(MAX_BOX, state.box + 1)
        due = on + timedelta(days=interval_days(box, latency_ms))
        return replace(state, box=box, due_date=due, last_reviewed=on, seen=seen)

    # Correct, but not due yet: no interval inflation.
    return replace(state, last_reviewed=on, seen=seen)


def due_label(due: date, on: date) -> str:
    """'due today' / 'tomorrow' / 'in 5 days' / 'in 3 weeks' / 'in 2 months'.

    Same wording and thresholds as ``dueLabel`` in word_trees/app.js.
    """
    d = (due - on).days
    if d <= 0:
        return "due today"
    if d == 1:
        return "tomorrow"
    if d < 14:
        return f"in {d} days"
    if d < 60:
        return f"in {round(d / 7)} weeks"
    return f"in {round(d / 30)} months"


def next_review_label(box: int, due: date, on: Optional[date] = None) -> str:
    """Short feedback line after an answer, e.g. 'Box 2 · next review in 3 days'."""
    on = on or today()
    when = due_label(due, on)
    if when == "due today":
        return f"Box {box} · due again today"
    return f"Box {box} · next review {when}"


# ---------------------------------------------------------------------------
# DB helpers (callers own commits)
# ---------------------------------------------------------------------------

_COLUMNS = "vocab_id, box, due_date, introduced_on, last_reviewed, seen, lapses"


def _from_row(row) -> ReviewState:
    vocab_id, box, due, intro, last, seen, lapses = row
    return ReviewState(
        vocab_id=vocab_id,
        box=box,
        due_date=date.fromisoformat(due),
        introduced_on=date.fromisoformat(intro),
        last_reviewed=date.fromisoformat(last) if last else None,
        seen=seen,
        lapses=lapses,
    )


def get_state(con: sqlite3.Connection, vocab_id: int) -> Optional[ReviewState]:
    row = con.execute(
        f"SELECT {_COLUMNS} FROM review_state WHERE vocab_id = ?", (vocab_id,)
    ).fetchone()
    return _from_row(row) if row else None


def save_state(con: sqlite3.Connection, s: ReviewState) -> None:
    """Insert or replace the row for ``s.vocab_id``.  Does not commit."""
    con.execute(
        f"INSERT INTO review_state ({_COLUMNS}, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(vocab_id) DO UPDATE SET "
        "  box = excluded.box, due_date = excluded.due_date, "
        "  introduced_on = excluded.introduced_on, "
        "  last_reviewed = excluded.last_reviewed, seen = excluded.seen, "
        "  lapses = excluded.lapses, updated_at = excluded.updated_at",
        (
            s.vocab_id, s.box, s.due_date.isoformat(), s.introduced_on.isoformat(),
            s.last_reviewed.isoformat() if s.last_reviewed else None,
            s.seen, s.lapses,
            datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        ),
    )


def record_answer(
    con: sqlite3.Connection,
    vocab_id: int,
    correct: bool,
    *,
    on: Optional[date] = None,
    latency_ms: Optional[float] = None,
) -> ReviewState:
    """Apply one answer to the stored schedule and return the new state.

    Does not commit (``storage.record_attempt`` commits the attempt and the
    schedule update together).
    """
    on = on or today()
    new = apply_answer(get_state(con, vocab_id), vocab_id, correct, on, latency_ms)
    save_state(con, new)
    return new


def local_date_of(ts: str) -> date:
    """Local calendar date of a stored attempt timestamp (ISO, usually UTC).

    Naive timestamps are treated as UTC, matching how attempts are written.
    """
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().date()


def seed_from_attempts(con: sqlite3.Connection) -> int:
    """Build ``review_state`` by replaying every past attempt in order.

    Used by the migration for DBs that have attempts but no schedule yet.
    Replaying through :func:`apply_answer` gives each item the box it would
    have had if the schedule had existed all along (so items last answered
    long ago come out due).  Existing rows are replaced.  Attempts whose
    vocab item no longer exists are ignored.  Does not commit.

    Returns the number of items seeded.
    """
    rows = con.execute(
        "SELECT a.vocab_id, a.is_correct, a.latency_ms, a.ts "
        "FROM attempts a JOIN vocab_items v ON v.id = a.vocab_id "
        "ORDER BY a.ts, a.id"
    ).fetchall()
    states: dict[int, ReviewState] = {}
    for vocab_id, is_correct, latency_ms, ts in rows:
        states[vocab_id] = apply_answer(
            states.get(vocab_id), vocab_id, bool(is_correct),
            local_date_of(ts), latency_ms,
        )
    for s in states.values():
        save_state(con, s)
    return len(states)
