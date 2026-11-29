"""Tests for the due counts / 7-day forecast / box distribution (issue #31)."""

from __future__ import annotations

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import srs, storage

TODAY = date(2026, 3, 10)


def _db():
    con = storage.connect(":memory:")
    storage.init_db(con)
    return con


def _item(con, id_, source="pipeline:a", box=None, due_in=None):
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, 'x', ?)",
                (id_, f"w{id_}", source))
    if box is not None:
        srs.save_state(con, srs.ReviewState(
            vocab_id=id_, box=box, due_date=TODAY + timedelta(days=due_in),
            introduced_on=TODAY - timedelta(days=30)))


def _sample():
    con = _db()
    _item(con, 1)                              # new
    _item(con, 2)                              # new
    _item(con, 3, box=0, due_in=0)             # due today
    _item(con, 4, box=2, due_in=-4)            # overdue
    _item(con, 5, box=1, due_in=1)             # tomorrow
    _item(con, 6, box=3, due_in=1)             # tomorrow, known
    _item(con, 7, box=4, due_in=6)             # last day of the window
    _item(con, 8, box=5, due_in=7)             # just outside the window
    _item(con, 9, box=6, due_in=60)
    _item(con, 10, "word_trees")               # new, other source
    _item(con, 11, "word_trees", box=0, due_in=-1)
    con.commit()
    return con


def test_counts_all_sources():
    s = storage.query_review_schedule(_sample(), today=TODAY)
    assert s["total"] == 11
    assert s["new"] == 3
    assert s["due_today"] == 3 and s["overdue"] == 2          # items 3, 4, 11
    assert s["learning"] == 4 and s["known"] == 4              # boxes 0-2 vs 3+
    assert s["boxes"] == {0: 2, 1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}
    assert s["new"] + s["learning"] + s["known"] == s["total"]


def test_seven_day_forecast():
    s = storage.query_review_schedule(_sample(), today=TODAY)
    assert [d for d, _ in s["forecast"]] == [TODAY + timedelta(days=i) for i in range(7)]
    assert [n for _, n in s["forecast"]] == [3, 2, 0, 0, 0, 0, 1]
    assert s["later"] == 2                                     # items 8 and 9
    scheduled = s["learning"] + s["known"]
    assert sum(n for _, n in s["forecast"]) + s["later"] == scheduled


def test_source_filter():
    con = _sample()
    s = storage.query_review_schedule(con, today=TODAY, source="word_trees")
    assert (s["total"], s["new"], s["due_today"], s["overdue"]) == (2, 1, 1, 1)
    s = storage.query_review_schedule(con, today=TODAY, default_pipeline_only=True)
    assert (s["total"], s["new"], s["due_today"]) == (9, 2, 2)
    s = storage.query_review_schedule(con, today=TODAY, source_prefix="pipeline:")
    assert s["total"] == 9


def test_numbers_match_the_queue_practice_uses():
    con = _sample()
    s = storage.query_review_schedule(con, today=TODAY)
    items = storage.select_practice_items(con, 100, default_pipeline_only=False, today=TODAY)
    assert sum(it["due"] for it in items) == s["due_today"]


def test_answering_moves_counts():
    con = _sample()
    storage.record_attempt(con, vocab_id=1, drill_type="en_to_de", prompt="p",
                           user_answer="w1", is_correct=True, error_tags="",
                           latency_ms=None, on=TODAY)
    s = storage.query_review_schedule(con, today=TODAY)
    assert s["new"] == 2
    assert s["boxes"][1] == 2 and s["forecast"][1][1] == 3     # due tomorrow


def test_without_review_state_table_returns_none():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE vocab_items (id INTEGER PRIMARY KEY, source TEXT)")
    assert storage.query_review_schedule(con, today=TODAY) is None


def test_empty_db():
    s = storage.query_review_schedule(_db(), today=TODAY)
    assert s["total"] == 0 and s["due_today"] == 0
    assert [n for _, n in s["forecast"]] == [0] * 7
