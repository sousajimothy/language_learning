"""Tests for the spaced-repetition schedule (issue #29)."""

from __future__ import annotations

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import srs, storage

D0 = date(2026, 11, 1)


def day(n: int) -> date:
    return D0 + timedelta(days=n)


# ---------------------------------------------------------------------------
# Pure rules (mirror word_trees/app.js recordAnswer)
# ---------------------------------------------------------------------------

def test_intervals_match_word_trees():
    assert srs.INTERVALS == (0, 1, 3, 7, 16, 35, 80)
    assert srs.KNOWN_BOX == 3


def test_correct_on_new_item_moves_to_box_1():
    s = srs.apply_answer(None, 7, True, D0)
    assert (s.vocab_id, s.box, s.due_date, s.introduced_on) == (7, 1, day(1), D0)
    assert (s.seen, s.lapses, s.last_reviewed) == (1, 0, D0)


def test_wrong_on_new_item_is_box_0_due_today_without_lapse():
    s = srs.apply_answer(None, 7, False, D0)
    assert (s.box, s.due_date, s.lapses, s.seen) == (0, D0, 0, 1)


def test_climbing_when_answered_on_due_date_follows_intervals():
    s, t, seen_boxes = None, D0, []
    for _ in range(8):
        s = srs.apply_answer(s, 1, True, t)
        seen_boxes.append((s.box, (s.due_date - t).days))
        t = s.due_date
    assert seen_boxes == [(1, 1), (2, 3), (3, 7), (4, 16), (5, 35), (6, 80),
                          (6, 80), (6, 80)]   # capped at the last box


def test_correct_before_due_does_not_inflate_interval():
    s = srs.apply_answer(None, 1, True, D0)          # box 1, due day 1
    again = srs.apply_answer(s, 1, True, D0)         # same day, not due
    assert (again.box, again.due_date) == (1, day(1))
    assert again.seen == 2
    s2 = srs.apply_answer(srs.apply_answer(s, 1, True, day(1)), 1, True, day(2))
    assert (s2.box, s2.due_date) == (2, day(4))      # day-2 answer not due


def test_overdue_item_moves_up_one_box_from_answer_day():
    s = srs.apply_answer(None, 1, True, D0)          # due day 1
    late = srs.apply_answer(s, 1, True, day(10))
    assert (late.box, late.due_date) == (2, day(13))


def test_wrong_resets_to_box_0_and_counts_lapse():
    s = srs.ReviewState(vocab_id=1, box=4, due_date=day(20), introduced_on=D0, seen=5)
    w = srs.apply_answer(s, 1, False, day(3))        # wrong even when not due
    assert (w.box, w.due_date, w.lapses, w.seen) == (0, day(3), 1, 6)
    w2 = srs.apply_answer(w, 1, False, day(3))       # already box 0: no new lapse
    assert (w2.box, w2.lapses) == (0, 1)
    assert w2.introduced_on == D0


def test_interval_days_is_the_latency_hook():
    # Latency is accepted but does not change intervals yet (TODO(srs-latency)).
    assert srs.interval_days(3) == srs.interval_days(3, latency_ms=12_000) == 7


@pytest.mark.parametrize("offset, label", [
    (-2, "due today"), (0, "due today"), (1, "tomorrow"), (3, "in 3 days"),
    (13, "in 13 days"), (16, "in 2 weeks"), (35, "in 5 weeks"), (80, "in 3 months"),
])
def test_due_label(offset, label):
    assert srs.due_label(day(offset), D0) == label


def test_next_review_label():
    assert srs.next_review_label(2, day(3), D0) == "Box 2 · next review in 3 days"
    assert srs.next_review_label(0, D0, D0) == "Box 0 · due again today"


def test_local_date_of_handles_naive_and_aware():
    assert srs.local_date_of("2026-03-16T12:00:00+00:00").isoformat().startswith("2026-03-1")
    assert srs.local_date_of("2026-03-16T12:00:00") == srs.local_date_of("2026-03-16T12:00:00+00:00")


# ---------------------------------------------------------------------------
# DB: table, record_attempt, migration
# ---------------------------------------------------------------------------

def _db(n_items: int = 3) -> sqlite3.Connection:
    con = storage.connect(":memory:")
    storage.init_db(con)
    for i in range(1, n_items + 1):
        con.execute(
            "INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, 'pipeline:t')",
            (i, f"Wort{i}", f"word{i}"),
        )
    con.commit()
    return con


def _answer(con, vocab_id, correct, on, ts="2026-11-01T10:00:00+00:00"):
    return storage.record_attempt(
        con, vocab_id=vocab_id, drill_type="en_to_de", prompt="p",
        user_answer="a", is_correct=correct, error_tags="", latency_ms=1500,
        ts=ts, on=on,
    )


def test_init_db_creates_review_state_and_sets_version():
    con = _db()
    assert "review_state" in storage.list_tables(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION


def test_record_attempt_logs_and_schedules():
    con = _db()
    s = _answer(con, 1, True, D0)
    assert (s.box, s.due_date) == (1, day(1))
    assert con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1
    assert srs.get_state(con, 1) == s
    _answer(con, 1, True, D0)                         # not due: no change
    assert srs.get_state(con, 1).box == 1
    _answer(con, 1, False, day(1))
    stored = srs.get_state(con, 1)
    assert (stored.box, stored.due_date, stored.seen) == (0, day(1), 3)
    assert con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 3


def test_record_attempt_rolls_back_attempt_when_schedule_fails():
    con = _db()
    with pytest.raises(sqlite3.IntegrityError):
        _answer(con, 999, True, D0)                   # unknown vocab id (FK)
    assert con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM review_state").fetchone()[0] == 0


def _legacy_db(path: Path) -> None:
    """A pre-#29 DB: tables without review_state, user_version 0, some attempts."""
    con = sqlite3.connect(str(path))
    con.executescript(storage._DDL_VOCAB_ITEMS + storage._DDL_ATTEMPTS)
    con.executemany(
        "INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, 'pipeline:t')",
        [(1, "Hund", "dog"), (2, "Katze", "cat"), (3, "Maus", "mouse")],
    )
    rows = [
        # item 1: correct, then correct next day (due) -> box 2
        (1, 1, "2026-03-16T12:00:00+00:00"),
        (1, 1, "2026-03-17T12:00:00+00:00"),
        # item 2: correct, correct same day (not due), then wrong -> box 0, 1 lapse
        (2, 1, "2026-03-16T12:00:00+00:00"),
        (2, 1, "2026-03-16T12:05:00+00:00"),
        (2, 0, "2026-03-20T12:00:00+00:00"),
    ]
    con.executemany(
        "INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, "
        "is_correct, error_tags, latency_ms, ts) VALUES (?, 'en_to_de', 'p', 'a', ?, '', 0, ?)",
        rows,
    )
    con.commit()
    con.close()


def test_migration_seeds_boxes_from_past_attempts(tmp_path):
    path = tmp_path / "legacy.db"
    _legacy_db(path)
    con = storage.connect(path)
    storage.init_db(con)

    s1, s2 = srs.get_state(con, 1), srs.get_state(con, 2)
    d16, d17, d20 = (srs.local_date_of(f"2026-03-{d}T12:00:00+00:00") for d in (16, 17, 20))
    assert (s1.box, s1.due_date, s1.introduced_on, s1.seen) == (2, d17 + timedelta(days=3), d16, 2)
    assert (s2.box, s2.due_date, s2.lapses, s2.seen) == (0, d20, 1, 3)
    assert srs.get_state(con, 3) is None              # never practised: new
    assert storage.schema_version(con) == storage.SCHEMA_VERSION


def test_migration_runs_once_and_keeps_live_schedule(tmp_path):
    path = tmp_path / "legacy.db"
    _legacy_db(path)
    con = storage.connect(path)
    storage.init_db(con)
    _answer(con, 3, True, D0)
    storage.init_db(con)                              # second run: no reseed
    assert srs.get_state(con, 3).box == 1
    assert con.execute("SELECT COUNT(*) FROM review_state").fetchone()[0] == 3


# ---------------------------------------------------------------------------
# Selection order: due first, then the weakness ranking
# ---------------------------------------------------------------------------

def _set_state(con, vocab_id, box, due):
    srs.save_state(con, srs.ReviewState(vocab_id=vocab_id, box=box, due_date=due,
                                        introduced_on=D0 - timedelta(days=30)))
    con.commit()


def test_due_items_come_first_most_overdue_then_lowest_box():
    con = _db(6)
    today = day(10)
    _set_state(con, 1, 2, day(12))     # not due
    _set_state(con, 2, 3, day(10))     # due today, box 3
    _set_state(con, 3, 1, day(5))      # most overdue
    _set_state(con, 4, 1, day(10))     # due today, box 1
    # 5, 6: new
    items = storage.select_practice_items(con, 10, seed=1, today=today)
    ids = [it["id"] for it in items]
    assert ids[:3] == [3, 4, 2]
    assert [it["due"] for it in items[:3]] == [True, True, True]
    assert set(ids[3:]) == {1, 5, 6}
    assert not any(it["due"] for it in items[3:])


def test_rest_falls_back_to_weakness_ranking():
    con = _db(3)
    today = date.today()
    _set_state(con, 1, 2, today + timedelta(days=3))   # not due, practised well
    _set_state(con, 2, 2, today + timedelta(days=3))   # not due, practised badly
    ts = (srs.today()).isoformat() + "T08:00:00+00:00"
    con.executemany(
        "INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, "
        "is_correct, error_tags, latency_ms, ts) VALUES (?, 'en_to_de', 'p', 'a', ?, '', 0, ?)",
        [(1, 1, ts), (1, 1, ts), (2, 0, ts), (2, 1, ts)],
    )
    con.commit()
    items = storage.select_practice_items(con, 10, seed=3, today=today)
    # item 3 is new (priority 1.0), item 2 at 50 %, item 1 at 100 %
    assert [it["id"] for it in items] == [3, 2, 1]


def test_due_items_take_the_slots_when_n_is_small():
    con = _db(5)
    _set_state(con, 4, 1, day(0))
    _set_state(con, 5, 2, day(1))
    items = storage.select_practice_items(con, 2, seed=0, today=day(2))
    assert [it["id"] for it in items] == [4, 5]


def test_due_first_false_gives_pure_weakness_ranking():
    con = _db(3)
    _set_state(con, 2, 1, day(0))
    items = storage.select_practice_items(con, 3, seed=0, today=day(5), due_first=False)
    assert not any(it["due"] for it in items)


def test_selection_respects_source_filter_for_due_items():
    con = _db(2)
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (3, 'X', 'x', 'pipeline:other')")
    con.commit()
    _set_state(con, 3, 1, day(0))
    items = storage.select_practice_items(con, 5, source="pipeline:t", today=day(5))
    assert 3 not in [it["id"] for it in items]
