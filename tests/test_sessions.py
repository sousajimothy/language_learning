"""Tests for practice sessions and the accuracy delta (issue #17). Temporary DBs only."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import sessions, storage


def _db():
    con = storage.connect(":memory:")
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (1, 'Hund', 'dog', 'pipeline:a')")
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (2, 'gehen', 'to go', 'word_trees')")
    return con


def _session(con, results, *, start="2026-11-29T10:00", vocab_id=1, sid=None):
    """Answers (1 = correct) one minute apart; returns the session id."""
    sid = sid or sessions.new_session_id()
    for k, ok in enumerate(results):
        storage.record_attempt(con, vocab_id=vocab_id, drill_type="en_to_de", prompt="p",
                               user_answer="a", is_correct=bool(ok), error_tags="",
                               latency_ms=900, ts=f"{start}:{k:02d}+00:00", session_id=sid)
    return sid


def test_new_session_ids_are_unique():
    assert len({sessions.new_session_id() for _ in range(100)}) == 100


def test_record_attempt_stores_the_session_id():
    con = _db()
    sid = _session(con, [1, 0])
    assert con.execute("SELECT DISTINCT session_id FROM attempts").fetchall() == [(sid,)]


def test_first_session_has_no_prior_session():
    con = _db()
    d = sessions.delta(con, _session(con, [1, 1, 0]))
    assert (d.current.pct, d.previous, d.points, d.direction) == (67, None, None, None)
    assert d.label() == "(no prior session)"


def test_improvement_same_and_lower():
    con = _db()
    _session(con, [1, 0, 0, 1, 1], start="2026-11-27T10:00")          # 60%
    up = sessions.delta(con, _session(con, [1, 1, 1, 1, 0], start="2026-11-28T10:00"))   # 80%
    assert (up.points, up.direction, up.label()) == (20, "up", "▲ +20%  (was 60%)")
    same = sessions.delta(con, _session(con, [1, 1, 1, 0, 1], start="2026-11-29T10:00"))
    assert (same.points, same.direction, same.label()) == (0, "same", "→ same as last (80%)")
    down = sessions.delta(con, _session(con, [1, 0, 1, 0, 0], start="2026-11-30T10:00"))
    assert (down.points, down.direction, down.label()) == (-40, "down", "▼ -40%  (was 80%)")


def test_points_use_the_rounded_percentages():
    con = _db()
    _session(con, [1, 1, 0], start="2026-11-28T10:00")                  # 66.7 -> 67
    d = sessions.delta(con, _session(con, [1, 0, 0], start="2026-11-29T10:00"))   # 33.3 -> 33
    assert (d.previous.pct, d.current.pct, d.points) == (67, 33, -34)


def test_short_sessions_are_not_compared():
    con = _db()
    _session(con, [0, 0, 0, 0], start="2026-11-27T10:00")               # 0%, compared
    _session(con, [1, 1], start="2026-11-28T10:00")                     # too short: skipped
    current = _session(con, [1, 1, 1], start="2026-11-29T10:00")
    d = sessions.delta(con, current)
    assert d.previous.pct == 0 and d.label() == "▲ +100%  (was 0%)"
    assert sessions.delta(con, _session(con, [1, 1], start="2026-11-30T10:00")) is None


def test_source_filter_applies_to_both_sessions():
    con = _db()
    early = sessions.new_session_id()
    _session(con, [0, 0, 0], start="2026-11-28T10:00", sid=early)                # pipeline 0%
    _session(con, [1, 1, 1], start="2026-11-28T10:10", vocab_id=2, sid=early)    # word trees 100%
    now = sessions.new_session_id()
    _session(con, [1, 1, 1], start="2026-11-29T10:00", sid=now)
    assert sessions.delta(con, now).label() == "▲ +50%  (was 50%)"
    assert sessions.delta(con, now, source_prefix="pipeline:").label() == "▲ +100%  (was 0%)"
    assert sessions.delta(con, now, source="word_trees") is None    # no word-tree answers now


def test_last_session_delta_for_stats():
    con = _db()
    assert sessions.last_session_delta(con) is None
    _session(con, [1, 0, 0, 0], start="2026-11-28T10:00")                # 25%
    assert sessions.last_session_delta(con).label() == "(no prior session)"
    _session(con, [1, 1, 1, 0], start="2026-11-29T10:00")                # 75%
    _session(con, [1], start="2026-11-30T10:00")                         # too short
    d = sessions.last_session_delta(con)
    assert (d.current.pct, d.label()) == (75, "▲ +50%  (was 25%)")
    assert d.as_dict() == {"session_id": d.current.session_id, "attempts": 4, "correct": 3,
                           "accuracy": 75, "previous_accuracy": 25, "previous_attempts": 4,
                           "points": 50, "direction": "up", "label": "▲ +50%  (was 25%)"}


_V4_ATTEMPTS = """
CREATE TABLE attempts (
    id INTEGER PRIMARY KEY, vocab_id INTEGER NOT NULL, drill_type TEXT NOT NULL,
    prompt TEXT NOT NULL, user_answer TEXT, is_correct INTEGER NOT NULL,
    error_tags TEXT, latency_ms INTEGER, ts TEXT NOT NULL, xp INTEGER NOT NULL DEFAULT 0
);
"""


def test_migration_v5_groups_past_answers_by_time_gaps(tmp_path):
    path = tmp_path / "v4.db"
    con = sqlite3.connect(str(path))
    con.executescript(storage._DDL_VOCAB_ITEMS + _V4_ATTEMPTS)
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (1, 'Hund', 'dog', 'pipeline:a')")
    stamps = ["2026-11-28T10:00:00+00:00", "2026-11-28T10:20:00+00:00",   # 20 min: same
              "2026-11-28T10:49:59+00:00",                                # 29:59: same
              "2026-11-28T11:20:00+00:00",                                # 30:01: new
              "2026-11-29T08:00:00",                                      # naive (UTC): new
              "2026-11-29T08:05:00+00:00"]
    con.executemany("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts) "
                    "VALUES (1, 'en_to_de', 'p', 1, ?)", [(t,) for t in stamps])
    con.execute("PRAGMA user_version = 4")
    con.commit()
    con.close()

    con = storage.connect(path)
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION == 5
    assert [r[0] for r in con.execute("SELECT session_id FROM attempts ORDER BY id")] == [
        "gap-1", "gap-1", "gap-1", "gap-4", "gap-5", "gap-5"]
    # Runs once; new answers keep their own ids.
    storage.init_db(con)
    assert con.execute("SELECT COUNT(DISTINCT session_id) FROM attempts").fetchone()[0] == 3
