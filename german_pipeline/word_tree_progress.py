"""
german_pipeline.word_tree_progress
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Word-tree progress in the shared review schedule (issue #36).

The Wortbäume app (``word_trees/``) used to keep its Leitner boxes in the
browser's ``localStorage``.  Inside the phone app (served at ``/app/trees/``)
it now reads and writes them through the API, so the word-tree verbs (source
``word_trees``, imported by #30) have one schedule shared with today's plan,
Streamlit and the CLI.

The browser format is kept on the wire so the app's code barely changes:
``{word: {box, due, intro, seen, lapses, last}}`` where ``due`` / ``intro`` /
``last`` are *local day numbers* (days since 1970-01-01, the app's
``today()``).  :func:`day_number` / :func:`from_day` convert.

* Quiz and review answers are saved like any other answer
  (``storage.record_attempt``) with drill types :data:`DRILL_TYPES`
  (``wt_de_en``, ``wt_en_de``, ``wt_cloze``; all multiple choice, XP ×1).
* "Got it" on a new verb's intro card stores it as introduced today (box 0,
  due today), as the app did; "I know this" / "Still learning" / back to new
  set the box directly (:func:`set_status`).
* :func:`import_progress` merges progress saved in a browser once.  Per verb
  the more recent review wins (browser ``last`` vs ``last_reviewed``); a
  verb the DB has never seen takes the browser state.  No attempts are
  invented, so XP, streaks and goals are not affected.  ``dry_run`` reports
  what would change without writing.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from german_pipeline import srs, storage

SOURCE = "word_trees"
EPOCH = date(1970, 1, 1)
#: Quiz kind in the app -> ``attempts.drill_type``.
DRILL_TYPES = {"de-en": "wt_de_en", "en-de": "wt_en_de", "cloze": "wt_cloze"}
STATUSES = ("known", "learning", "new")


def day_number(d: date) -> int:
    """Local day number as the app's ``today()`` computes it."""
    return (d - EPOCH).days


def from_day(n: int) -> date:
    return EPOCH + timedelta(days=int(n))


def to_browser(s: srs.ReviewState) -> dict:
    """A review state in the app's ``progress[key]`` format."""
    out = {"box": s.box, "due": day_number(s.due_date), "intro": day_number(s.introduced_on),
           "seen": s.seen, "lapses": s.lapses}
    if s.last_reviewed:
        out["last"] = day_number(s.last_reviewed)
    return out


def vocab_ids(con: sqlite3.Connection) -> dict[str, int]:
    """Word-tree verb (``lemma``) -> vocab id."""
    return {lemma: vid for vid, lemma in con.execute(
        "SELECT id, lemma FROM vocab_items WHERE source = ? AND lemma IS NOT NULL", (SOURCE,))}


def vocab_id(con: sqlite3.Connection, word: str) -> Optional[int]:
    row = con.execute("SELECT id FROM vocab_items WHERE source = ? AND lemma = ?",
                      (SOURCE, word)).fetchone()
    return row[0] if row else None


def progress(con: sqlite3.Connection) -> dict[str, dict]:
    """``{word: state}`` for every word-tree verb with a review state."""
    rows = con.execute(
        "SELECT v.lemma, r.vocab_id, r.box, r.due_date, r.introduced_on, r.last_reviewed, "
        "       r.seen, r.lapses "
        "FROM review_state r JOIN vocab_items v ON v.id = r.vocab_id "
        "WHERE v.source = ? AND v.lemma IS NOT NULL", (SOURCE,)).fetchall()
    return {lemma: to_browser(srs._from_row(row)) for lemma, *row in rows}


# ---------------------------------------------------------------------------
# Writes (each commits)
# ---------------------------------------------------------------------------

def introduce(con: sqlite3.Connection, vid: int, *, today: Optional[date] = None) -> srs.ReviewState:
    """A new verb's intro card was shown: box 0, due today (no-op if it has a state)."""
    today = today or srs.today()
    state = srs.get_state(con, vid)
    if state is None:
        state = srs.ReviewState(vocab_id=vid, box=0, due_date=today, introduced_on=today)
        srs.save_state(con, state)
        con.commit()
    return state


def set_status(con: sqlite3.Connection, vid: int, status: str, *,
               today: Optional[date] = None) -> Optional[srs.ReviewState]:
    """The app's "I know this" / "Still learning" / back to new.  Returns the new
    state (``None`` for new)."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    today = today or srs.today()
    if status == "new":
        con.execute("DELETE FROM review_state WHERE vocab_id = ?", (vid,))
        con.commit()
        return None
    state = srs.get_state(con, vid) or srs.ReviewState(
        vocab_id=vid, box=0, due_date=today, introduced_on=today)
    if status == "known":
        box = max(state.box, srs.KNOWN_BOX)
        state = srs.ReviewState(vocab_id=vid, box=box, due_date=today + timedelta(days=srs.INTERVALS[box]),
                                introduced_on=state.introduced_on, last_reviewed=state.last_reviewed,
                                seen=state.seen, lapses=state.lapses)
    else:
        state = srs.ReviewState(vocab_id=vid, box=0, due_date=today,
                                introduced_on=state.introduced_on, last_reviewed=state.last_reviewed,
                                seen=state.seen, lapses=state.lapses)
    srs.save_state(con, state)
    con.commit()
    return state


def record(con: sqlite3.Connection, vid: int, *, kind: str, correct: bool, prompt: str,
           answer: str, latency_ms: Optional[int] = None, session_id: Optional[str] = None,
           today: Optional[date] = None) -> srs.ReviewState:
    """Save one quiz / review answer (graded in the app: multiple choice)."""
    if kind not in DRILL_TYPES:
        raise ValueError(f"kind must be one of {tuple(DRILL_TYPES)}")
    return storage.record_attempt(
        con, vocab_id=vid, drill_type=DRILL_TYPES[kind], prompt=prompt, user_answer=answer,
        is_correct=correct, error_tags="" if correct else "mcq", latency_ms=latency_ms,
        on=today or srs.today(), session_id=session_id,
    )


# ---------------------------------------------------------------------------
# One-time import of browser progress
# ---------------------------------------------------------------------------

@dataclass
class ImportReport:
    added: list[str] = field(default_factory=list)       # DB had no state: browser state taken
    updated: list[str] = field(default_factory=list)     # browser reviewed more recently
    kept: list[str] = field(default_factory=list)        # DB is as recent or newer
    unknown: list[str] = field(default_factory=list)     # not a word-tree verb in the DB
    invalid: list[str] = field(default_factory=list)     # malformed entry
    dry_run: bool = False

    def as_dict(self) -> dict:
        return {"added": len(self.added), "updated": len(self.updated), "kept": len(self.kept),
                "unknown": sorted(self.unknown), "invalid": sorted(self.invalid),
                "added_words": sorted(self.added), "updated_words": sorted(self.updated),
                "dry_run": self.dry_run}


def _state_from_browser(vid: int, p: dict, today: date) -> srs.ReviewState:
    box = min(max(int(p["box"]), 0), srs.MAX_BOX)
    due = from_day(p["due"])
    last = from_day(p["last"]) if p.get("last") is not None else None
    intro = p.get("intro")
    # Old entries have no intro day: the earliest day known, never after today.
    introduced = from_day(intro) if intro is not None else min(x for x in (due, last, today) if x)
    return srs.ReviewState(vocab_id=vid, box=box, due_date=due, introduced_on=introduced,
                           last_reviewed=last, seen=max(0, int(p.get("seen") or 0)),
                           lapses=max(0, int(p.get("lapses") or 0)))


def import_progress(con: sqlite3.Connection, browser: dict, *, dry_run: bool = False,
                    today: Optional[date] = None) -> ImportReport:
    """Merge ``{word: {box, due, ...}}`` saved in a browser into the schedule.

    Per word: no DB state -> take the browser state; both -> the one with the
    more recent review wins (browser ``last`` vs ``last_reviewed``; a browser
    entry without ``last`` never replaces a DB state).  Commits unless
    *dry_run*.
    """
    report = ImportReport(dry_run=dry_run)
    today = today or srs.today()
    ids = vocab_ids(con)
    for word, p in sorted(browser.items()):
        vid = ids.get(word)
        if vid is None:
            report.unknown.append(word)
            continue
        try:
            new = _state_from_browser(vid, p, today)
        except (KeyError, TypeError, ValueError, OverflowError):
            report.invalid.append(word)
            continue
        old = srs.get_state(con, vid)
        if old is None:
            report.added.append(word)
        elif new.last_reviewed and (old.last_reviewed is None or new.last_reviewed > old.last_reviewed):
            report.updated.append(word)
        else:
            report.kept.append(word)
            continue
        if not dry_run:
            srs.save_state(con, new)
    if not dry_run:
        con.commit()
    return report
