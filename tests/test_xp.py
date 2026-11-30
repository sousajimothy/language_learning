"""Tests for XP and levels (issue #12). Temporary DBs and simulated dates only."""

from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import storage, xp

TODAY = date(2026, 11, 30)


# ---------------------------------------------------------------------------
# XP per answer
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("drill, correct, tags, expected", [
    ("en_to_de", True, "", 10),
    ("en_to_de", True, "typo", 10),           # accepted typo is a correct answer
    ("en_to_de", True, "umlaut", 10),         # ae/oe/ue/ss accepted
    ("mcq_en_to_de", True, "", 10),
    ("mcq_article", True, "", 10),
    ("article", True, "", 12),                # 1.2x
    ("cloze", True, "", 15),                  # 1.5x
    ("en_to_de", False, "near_miss", 5),      # partial credit
    ("cloze", False, "near_miss", 8),         # 7.5 rounds half up
    ("article", False, "near_miss", 6),
    ("en_to_de", False, "", 0),
    ("en_to_de", False, "umlaut", 0),
    ("article", False, "article", 0),
    ("mcq_article", False, "mcq article", 0),
    ("some_old_drill", True, "", 10),         # unknown types count 1.0
    ("en_to_de", False, None, 0),
])
def test_attempt_xp(drill, correct, tags, expected):
    assert xp.attempt_xp(drill, correct, tags) == expected


def test_xp_is_never_negative():
    for drill in [*xp.MULTIPLIER, "other"]:
        for tags in ("", "near_miss", "typo", "umlaut", "article", "mcq"):
            for correct in (True, False):
                assert xp.attempt_xp(drill, correct, tags) >= 0


def test_bonus_drills():
    assert xp.has_bonus("cloze") and xp.has_bonus("article")
    assert not any(xp.has_bonus(d) for d in ("en_to_de", "mcq_en_to_de", "mcq_article", "x"))


# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("total, level", [
    (0, 1), (499, 1), (500, 2), (1499, 2), (1500, 3), (2999, 3), (3000, 4),
    (5999, 4), (6000, 5), (10999, 5), (11000, 6), (16000, 7), (-5, 1),
])
def test_level_for(total, level):
    assert xp.level_for(total) == level


def test_level_start_matches_level_for():
    for level in range(1, 12):
        start = xp.level_start(level)
        assert xp.level_for(start) == level
        assert xp.level_for(start - 1) == max(1, level - 1)


def test_level_up():
    assert xp.level_up(490, 505) == 2
    assert xp.level_up(0, 1600) == 3            # skips a level: reports the new one
    assert xp.level_up(500, 520) is None
    assert xp.level_up(0, 0) is None


def test_progress():
    p = xp.Progress(total=1840, today=120)
    assert (p.level, p.level_start, p.next_level_at, p.to_next) == (3, 1500, 3000, 1160)
    assert p.level_fraction == pytest.approx(340 / 1500)
    assert p.as_dict() == {"total": 1840, "today": 120, "level": 3, "level_start": 1500,
                           "next_level_at": 3000, "to_next": 1160}


# ---------------------------------------------------------------------------
# Stored per answer, total persisted
# ---------------------------------------------------------------------------

def _ts(day: date, hour: int = 12) -> str:
    local = datetime.combine(day, time(hour)).astimezone()
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _db():
    con = storage.connect(":memory:")
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source) "
                "VALUES (1, 'Hund', 'der Hund', 'dog', 'pipeline:a')")
    return con


def _answer(con, drill, correct, tags="", day=TODAY, hour=12):
    storage.record_attempt(con, vocab_id=1, drill_type=drill, prompt="p", user_answer="a",
                           is_correct=correct, error_tags=tags, latency_ms=1000,
                           ts=_ts(day, hour), on=day)


def test_record_attempt_stores_the_xp():
    con = _db()
    _answer(con, "cloze", True)
    _answer(con, "en_to_de", False, "near_miss")
    _answer(con, "article", False, "article")
    assert [r[0] for r in con.execute("SELECT xp FROM attempts ORDER BY id")] == [15, 5, 0]
    assert xp.total_xp(con) == 20


def test_total_and_today_across_days():
    con = _db()
    _answer(con, "en_to_de", True, day=TODAY - timedelta(days=1), hour=23)
    _answer(con, "cloze", True, day=TODAY, hour=0)
    _answer(con, "article", True, day=TODAY, hour=22)
    p = xp.get_progress(con, today=TODAY)
    assert (p.total, p.today) == (37, 27)
    assert xp.get_progress(con, today=TODAY + timedelta(days=1)).today == 0


def test_no_attempts_is_level_one():
    p = xp.get_progress(_db(), today=TODAY)
    assert (p.total, p.today, p.level, p.to_next) == (0, 0, 1, 500)


_V2_ATTEMPTS = """
CREATE TABLE attempts (
    id INTEGER PRIMARY KEY, vocab_id INTEGER NOT NULL, drill_type TEXT NOT NULL,
    prompt TEXT NOT NULL, user_answer TEXT, is_correct INTEGER NOT NULL,
    error_tags TEXT, latency_ms INTEGER, ts TEXT NOT NULL
);
"""


def test_migration_v3_backfills_xp_for_past_answers(tmp_path):
    path = tmp_path / "v2.db"
    con = sqlite3.connect(str(path))
    con.executescript(storage._DDL_VOCAB_ITEMS + _V2_ATTEMPTS)
    con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (1, 'Hund', 'dog', 'pipeline:a')")
    con.executemany(
        "INSERT INTO attempts (vocab_id, drill_type, prompt, user_answer, is_correct, error_tags, ts) "
        "VALUES (1, ?, 'p', 'a', ?, ?, ?)",
        [("cloze", 1, "", _ts(TODAY)), ("en_to_de", 0, "near_miss", _ts(TODAY)),
         ("mcq_article", 0, "mcq article", _ts(TODAY)), ("article", 1, None, _ts(TODAY))],
    )
    con.execute("PRAGMA user_version = 2")
    con.commit()
    con.close()

    con = storage.connect(path)
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION == 3
    assert [r[0] for r in con.execute("SELECT xp FROM attempts ORDER BY id")] == [15, 5, 0, 12]
    # Runs once: a later init_db keeps stored XP as it is.
    con.execute("UPDATE attempts SET xp = 99 WHERE id = 1")
    con.commit()
    storage.init_db(con)
    assert xp.total_xp(con) == 99 + 5 + 0 + 12
