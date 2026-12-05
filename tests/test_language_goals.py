"""Per-language daily goal and new-word cap, shared streak and XP (issue #102).

Temporary DBs and simulated dates only.
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cli import app as cli_app
from german_pipeline import api, daily, goals, srs, storage, streak, xp

TODAY = date(2026, 11, 30)
D = timedelta(days=1)
DE_IDS = range(1, 31)          # German items 1–30
FR_IDS = range(31, 61)         # French items 31–60


def _ts(day: date, hour: int = 12) -> str:
    local = datetime.combine(day, time(hour)).astimezone()
    return local.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _fill(con: sqlite3.Connection) -> None:
    for i in DE_IDS:
        con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, 'pipeline:a')",
                    (i, f"wort{i}", f"word {i}"))
    for i in FR_IDS:
        con.execute("INSERT INTO vocab_items (id, de, en, source, language) "
                    "VALUES (?, ?, ?, 'pipeline:a', 'fr')", (i, f"mot{i}", f"word {i}"))


def _db(de_goal=5, fr_goal=6):
    con = storage.connect(":memory:")
    storage.init_db(con)
    _fill(con)
    daily.set_settings(con, goal=de_goal, new_per_day=10)
    daily.set_settings(con, goal=fr_goal, new_per_day=8, language="fr")
    return con


def _answer(con, vocab_id, day=TODAY, correct=True):
    storage.record_attempt(con, vocab_id=vocab_id, drill_type="en_to_de", prompt="p",
                           user_answer="a", is_correct=correct, error_tags="",
                           latency_ms=900, ts=_ts(day), on=day)


def _practise(con, day, n, language="de"):
    """Answer the first *n* items of *day*'s plan in *language*."""
    for vid in daily.today_plan(con, today=day, language=language).item_ids[:n]:
        _answer(con, vid, day)


def _goal_rows(con):
    return con.execute("SELECT day, language, goal, done FROM goal_days ORDER BY day, language").fetchall()


# ---------------------------------------------------------------------------
# Settings: one goal and new-word cap per language
# ---------------------------------------------------------------------------

def test_german_keeps_its_settings_keys():
    assert daily.setting_keys() == ("daily_review_goal", "new_per_day")
    assert daily.setting_keys("de") == ("daily_review_goal", "new_per_day")
    assert daily.setting_keys("fr") == ("daily_review_goal:fr", "new_per_day:fr")


def test_german_values_carry_over_and_french_starts_from_the_defaults():
    con = storage.connect(":memory:")
    storage.init_db(con)
    # Settings stored before #102 (the legacy keys).
    con.executemany("INSERT INTO settings (key, value) VALUES (?, ?)",
                    [("daily_review_goal", "35"), ("new_per_day", "4")])
    assert daily.get_settings(con) == daily.Settings(goal=35, new_per_day=4)
    assert daily.get_settings(con, "de") == daily.Settings(goal=35, new_per_day=4)
    assert daily.get_settings(con, "fr") == daily.Settings(
        goal=daily.DEFAULT_GOAL, new_per_day=daily.DEFAULT_NEW_PER_DAY)


def test_setting_one_language_leaves_the_other_alone():
    con = _db(de_goal=5, fr_goal=6)
    assert daily.set_settings(con, goal=12, language="fr") == daily.Settings(goal=12, new_per_day=8)
    assert daily.get_settings(con, "de") == daily.Settings(goal=5, new_per_day=10)
    daily.set_settings(con, new_per_day=999, language="fr")             # clamped
    assert daily.get_settings(con, "fr").new_per_day == daily.NEW_PER_DAY_RANGE[1]
    assert daily.get_settings(con).new_per_day == 10


def test_each_language_plans_its_own_items_with_its_own_goal_and_cap():
    con = _db(de_goal=5, fr_goal=6)
    de = daily.today_plan(con, today=TODAY)
    fr = daily.today_plan(con, today=TODAY, language="fr")
    assert set(de.item_ids) <= set(DE_IDS) and len(de.item_ids) == 10    # German cap 10
    assert set(fr.item_ids) <= set(FR_IDS) and len(fr.item_ids) == 8     # French cap 8
    assert (de.goal, fr.goal) == (5, 6)


# ---------------------------------------------------------------------------
# Goal days: one row per day and language
# ---------------------------------------------------------------------------

def test_an_answer_counts_towards_its_items_language():
    con = _db(de_goal=5, fr_goal=6)
    _practise(con, TODAY, 5, "fr")
    assert goals.status(con, today=TODAY, language="fr").done == 5
    assert goals.status(con, today=TODAY).done == 0                     # German untouched
    _practise(con, TODAY, 1, "fr")
    assert goals.met_on(con, TODAY, "fr") and not goals.met_on(con, TODAY)
    assert goals.met_on(con, TODAY, None)                                # in any language
    assert _goal_rows(con) == [(TODAY.isoformat(), "fr", 6, 6)]


def test_both_languages_can_meet_their_goal_on_the_same_day():
    con = _db(de_goal=5, fr_goal=6)
    _practise(con, TODAY, 5, "de")
    _practise(con, TODAY, 6, "fr")
    assert _goal_rows(con) == [(TODAY.isoformat(), "de", 5, 5), (TODAY.isoformat(), "fr", 6, 6)]
    _practise(con, TODAY, 8, "fr")                                       # more answers: no new row
    assert len(_goal_rows(con)) == 2
    assert streak.goal_days(con) == {TODAY}                              # one goal day for the streak


# ---------------------------------------------------------------------------
# Shared streak and XP
# ---------------------------------------------------------------------------

def test_practising_only_french_keeps_the_streak_alive():
    con = _db()
    _practise(con, TODAY - 2 * D, 2, "de")
    _practise(con, TODAY - D, 2, "fr")                                   # French only
    _practise(con, TODAY, 1, "fr")
    assert streak.get_streak(con, today=TODAY).current == 3


def test_goal_days_in_mixed_languages_earn_a_freeze():
    con = _db(de_goal=5, fr_goal=6)
    _practise(con, TODAY - 3 * D, 5, "de")                               # German goal
    _practise(con, TODAY - 2 * D, 6, "fr")                               # French goal
    _practise(con, TODAY - D, 5, "de")                                   # German goal again
    s = streak.get_streak(con, today=TODAY - D)
    assert (s.current, s.freezes, s.freeze_earned_today) == (3, 1, True)


def test_a_day_with_both_goals_met_counts_once():
    con = _db(de_goal=5, fr_goal=6)
    for back in (3, 2):                                                  # two days, both languages
        _practise(con, TODAY - back * D, 5, "de")
        _practise(con, TODAY - back * D, 6, "fr")
    s = streak.get_streak(con, today=TODAY - 2 * D)
    assert (s.freezes, s.goal_run, s.next_freeze_in) == (0, 2, 1)


def test_a_french_goal_day_and_a_freeze_cover_a_missed_day():
    con = _db(de_goal=5, fr_goal=6)
    for back, lang in ((5, "fr"), (4, "de"), (3, "fr")):
        _practise(con, TODAY - back * D, 6 if lang == "fr" else 5, lang)
    # Nothing on day -2; a French answer yesterday and today.
    _practise(con, TODAY - D, 1, "fr")
    _practise(con, TODAY, 1, "fr")
    s = streak.get_streak(con, today=TODAY)
    assert (s.current, s.freezes, s.frozen_days) == (5, 0, (TODAY - 2 * D,))


def test_a_french_day_below_its_goal_is_not_a_goal_day():
    con = _db(de_goal=5, fr_goal=6)
    _practise(con, TODAY - D, 5, "fr")                                   # 5 of 6
    assert streak.goal_days(con) == set()
    assert streak.get_streak(con, today=TODAY - D).goal_run == 0


def test_xp_is_shared():
    con = _db()
    _answer(con, DE_IDS[0])
    after_de = xp.total_xp(con)
    _answer(con, FR_IDS[0])
    assert after_de > 0 and xp.total_xp(con) == 2 * after_de
    assert xp.get_progress(con, today=TODAY).today == xp.total_xp(con)


def test_welcome_back_is_per_language():
    con = _db()
    _practise(con, TODAY - 10 * D, 3, "fr")                              # French: 10 days ago
    _practise(con, TODAY - D, 3, "de")                                   # German: yesterday
    fr = daily.today_plan(con, today=TODAY, language="fr")
    de = daily.today_plan(con, today=TODAY)
    assert fr.welcome_back and fr.gap_days == 10 and fr.new_cap == 0
    assert not de.welcome_back and de.gap_days == 1 and de.new_cap == 10
    assert daily.last_active_before(con, TODAY) == TODAY - D            # any language


# ---------------------------------------------------------------------------
# Migration v7
# ---------------------------------------------------------------------------

_V6_GOAL_DAYS = """
CREATE TABLE goal_days (
    day     TEXT PRIMARY KEY,
    goal    INTEGER NOT NULL,
    done    INTEGER NOT NULL,
    met_at  TEXT
);
"""


def _v6_db(path: Path) -> None:
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("DROP TABLE goal_days")
    con.executescript(_V6_GOAL_DAYS)
    con.executemany("INSERT INTO goal_days VALUES (?, ?, ?, ?)", [
        ((TODAY - 2 * D).isoformat(), 20, 21, None),
        ((TODAY - D).isoformat(), 20, 20, "2026-11-29T10:00:00+00:00")])
    con.execute("PRAGMA user_version = 6")
    con.commit()
    con.close()


def test_migration_v7_makes_old_goal_days_german(tmp_path):
    path = tmp_path / "v6.db"
    _v6_db(path)
    con = storage.connect(path)
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION == 7
    assert con.execute("SELECT day, language, goal, done, met_at FROM goal_days ORDER BY day").fetchall() == [
        ((TODAY - 2 * D).isoformat(), "de", 20, 21, None),
        ((TODAY - D).isoformat(), "de", 20, 20, "2026-11-29T10:00:00+00:00")]
    pk = [r[1] for r in sorted(con.execute("PRAGMA table_info(goal_days)"), key=lambda r: r[5]) if r[5]]
    assert pk == ["day", "language"]
    assert "goal_days_v6" not in storage.list_tables(con)
    # A French row on a German goal day is allowed now.
    con.execute("INSERT INTO goal_days (day, language, goal, done) VALUES (?, 'fr', 5, 5)",
                ((TODAY - D).isoformat(),))
    con.commit()
    assert streak.goal_days(con) == {TODAY - 2 * D, TODAY - D}
    con.close()

    con = storage.connect(path)                                          # idempotent
    storage.init_db(con)
    assert con.execute("SELECT COUNT(*) FROM goal_days").fetchone()[0] == 3
    con.close()


def test_new_db_goal_days_has_the_language_key():
    con = storage.connect(":memory:")
    storage.init_db(con)
    cols = {r[1]: r for r in con.execute("PRAGMA table_info(goal_days)")}
    assert cols["language"][4] == "'de'" and cols["day"][5] == 1 and cols["language"][5] == 2


# ---------------------------------------------------------------------------
# API and CLI
# ---------------------------------------------------------------------------

def _file_db(tmp_path) -> Path:
    path = tmp_path / "lang.db"
    con = storage.connect(path)
    storage.init_db(con)
    _fill(con)
    daily.set_settings(con, goal=5, new_per_day=10)
    daily.set_settings(con, goal=6, new_per_day=7, language="fr")
    con.close()
    return path


def test_api_queue_per_language(tmp_path):
    db = _file_db(tmp_path)
    with TestClient(api.create_app(db)) as c:
        de = c.get("/queue").json()
        fr = c.get("/queue", params={"language": "fr"}).json()
        bad = c.get("/queue", params={"language": "xx"})
    assert de["language"] == "de" and fr["language"] == "fr"
    assert {i["vocab_id"] for i in de["items"]} <= set(DE_IDS)
    assert {i["vocab_id"] for i in fr["items"]} <= set(FR_IDS) and fr["count"] == 7
    assert (de["goal"]["goal"], fr["goal"]["goal"]) == (5, 6)
    assert bad.status_code == 422 and "unknown language" in bad.text.lower()


def test_api_extra_items_stay_in_the_language(tmp_path):
    db = _file_db(tmp_path)
    with TestClient(api.create_app(db)) as c:
        fr = c.get("/queue", params={"language": "fr", "extra": True, "n": 15}).json()
    assert fr["items"] and {i["vocab_id"] for i in fr["items"]} <= set(FR_IDS)


def test_api_answer_counts_towards_its_items_language(tmp_path):
    db = _file_db(tmp_path)
    base = {"drill_type": "en_to_de", "prompt": "p", "answer": "x"}
    with TestClient(api.create_app(db)) as c:
        out = c.post("/answers", json={**base, "vocab_id": FR_IDS[0], "language": "fr"}).json()
        assert (out["goal"]["goal"], out["goal"]["done"]) == (6, 1)
        out = c.post("/answers", json={**base, "vocab_id": FR_IDS[1]}).json()   # no language: fine
        assert out["goal"]["done"] == 2
        r = c.post("/answers", json={**base, "vocab_id": DE_IDS[0], "language": "fr"})
        assert r.status_code == 422 and "is in 'de'" in r.text
        assert c.get("/queue").json()["goal"]["done"] == 0                     # German goal untouched
        assert c.get("/queue", params={"language": "fr"}).json()["goal"]["done"] == 2
    con = storage.connect(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 2
    finally:
        con.close()


def test_api_french_goal_met_on_the_answer_that_reaches_it(tmp_path):
    db = _file_db(tmp_path)
    base = {"drill_type": "en_to_de", "prompt": "p", "answer": "x"}
    with TestClient(api.create_app(db)) as c:
        ids = c.get("/queue", params={"language": "fr"}).json()["items"]
        ids = [i["vocab_id"] for i in ids][:6]
        outs = [c.post("/answers", json={**base, "vocab_id": v, "language": "fr"}).json() for v in ids]
    assert [o["goal"]["just_met"] for o in outs] == [False] * 5 + [True]
    con = storage.connect(db)
    try:
        assert con.execute("SELECT language FROM goal_days").fetchall() == [("fr",)]
    finally:
        con.close()


def test_cli_goal_per_language(tmp_path):
    db = _file_db(tmp_path)
    runner = CliRunner()
    r = runner.invoke(cli_app, ["goal", "12", "--language", "fr", "--new-per-day", "3", "--db", str(db)])
    assert r.exit_code == 0, r.output
    assert "Daily goal (French) set to 12." in r.output
    assert "New words per day (French) set to 3." in r.output
    con = storage.connect(db)
    try:
        assert daily.get_settings(con, "fr") == daily.Settings(goal=12, new_per_day=3)
        assert daily.get_settings(con) == daily.Settings(goal=5, new_per_day=10)
    finally:
        con.close()
    r = runner.invoke(cli_app, ["goal", "--language", "xx", "--db", str(db)])
    assert r.exit_code == 1


def test_cli_plan_per_language(tmp_path):
    db = _file_db(tmp_path)
    r = CliRunner().invoke(cli_app, ["plan", "--language", "fr", "--db", str(db)])
    assert r.exit_code == 0, r.output
    assert r.output.startswith("French · ") and "daily goal 6" in r.output
    r = CliRunner().invoke(cli_app, ["plan", "--db", str(db)])
    assert r.exit_code == 0 and not r.output.startswith("French")
