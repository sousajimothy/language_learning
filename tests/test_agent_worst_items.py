"""Tests for the AI Agent's get_worst_items tool (issue #51)."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import agent, storage


def _ts(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(
        microsecond=0).isoformat()


def _db(n_items: int = 6):
    con = storage.connect(":memory:")
    storage.init_db(con)
    con.executemany(
        "INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, 'pipeline:t')",
        [(i, f"Wort{i}", f"word{i}") for i in range(1, n_items + 1)],
    )
    con.commit()
    return con


def _attempt(con, vocab_id, correct, days_ago=1):
    con.execute(
        "INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, "
        "error_tags, latency_ms, ts) VALUES (?, 'en_to_de', 'p', 'a', ?, '', 0, ?)",
        (vocab_id, int(correct), _ts(days_ago)),
    )
    con.commit()


def _practised(con):
    # item 2: 0/2, item 3: 1/2, item 4: 2/2; items 1, 5, 6 never practised
    for vid, results in {2: (0, 0), 3: (1, 0), 4: (1, 1)}.items():
        for ok in results:
            _attempt(con, vid, ok)


def test_default_returns_only_practised_items_lowest_accuracy_first():
    con = _db()
    _practised(con)
    rows = agent._tool_get_worst_items(con, n=10, days=30)
    assert [r["id"] for r in rows] == [2, 3, 4]
    assert all(r["attempts_window"] >= 1 for r in rows)
    assert [r["acc_window"] for r in rows] == [0.0, 0.5, 1.0]


def test_null_behaves_like_false():
    con = _db()
    _practised(con)
    rows = agent._tool_get_worst_items(con, n=10, days=30, include_unattempted=None)
    assert [r["id"] for r in rows] == [2, 3, 4]


def test_include_unattempted_lets_unpractised_items_in():
    con = _db()
    _practised(con)
    rows = agent._tool_get_worst_items(con, n=10, days=30, include_unattempted=True)
    ids = [r["id"] for r in rows]
    assert set(ids) == {1, 2, 3, 4, 5, 6}
    assert set(ids[:3]) == {1, 5, 6}                 # unseen rank as weakest, as before
    assert all(r["attempts_window"] == 0 for r in rows[:3])


def test_no_attempts_in_window_returns_empty_list():
    con = _db()
    assert agent._tool_get_worst_items(con, n=5, days=30) == []
    _attempt(con, 2, False, days_ago=40)             # outside the 30-day window
    assert agent._tool_get_worst_items(con, n=5, days=30) == []
    assert [r["id"] for r in agent._tool_get_worst_items(con, n=5, days=60)] == [2]


def test_schema_and_dispatch():
    schema = next(t for t in agent.TOOLS_SCHEMA if t["function"]["name"] == "get_worst_items")
    params = schema["function"]["parameters"]
    assert params["required"] == ["n", "days", "include_unattempted"]   # strict mode
    assert params["properties"]["include_unattempted"]["type"] == ["boolean", "null"]

    con = _db()
    _practised(con)
    rows = agent._dispatch_tool_call(
        con, "get_worst_items", {"n": 2, "days": 30, "include_unattempted": None})
    assert [r["id"] for r in rows] == [2, 3]
