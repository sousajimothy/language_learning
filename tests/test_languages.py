"""Tests for the language column (schema v6, issue #100). Temporary DBs only.

A French row must never show up in German practice: queues, the daily
plan, stats, weak items, the review forecast and the Reader/tutor lexicons
all filter by language (German by default).
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import (api, chat_import, daily, explainers, ingest_export, reader,
                             srs, storage)

TODAY = srs.today()
CUTOFF = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat()

# The schema of vocab_items before v6 (as created by schema v2..v5).
_V5_VOCAB_ITEMS = """
CREATE TABLE vocab_items (
    id INTEGER PRIMARY KEY, de TEXT, de_mit_artikel TEXT, en TEXT, af TEXT, notes TEXT,
    word_type TEXT, lemma TEXT, created_at TEXT, source TEXT, plural TEXT, enriched_at TEXT
);
"""

DE = [(1, "Hund", "der Hund", "dog"), (2, "Katze", "die Katze", "cat"),
      (3, "Haus", "das Haus", "house")]
FR = [(11, "chien", "le chien", "dog"), (12, "chat", "le chat", "cat"),
      (13, "maison", "la maison", "house")]


def _db(path=":memory:") -> sqlite3.Connection:
    con = storage.connect(path)
    storage.init_db(con)
    for vid, de, mit, en in DE:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                    "VALUES (?, ?, ?, ?, 'Substantiv', 'pipeline:t')", (vid, de, mit, en))
    for vid, fr, mit, en in FR:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source, language) "
                    "VALUES (?, ?, ?, ?, 'nom', 'pipeline:t', 'fr')", (vid, fr, mit, en))
    con.commit()
    return con


def _answer(con, vid, correct, days_ago=0):
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(microsecond=0).isoformat()
    storage.record_attempt(con, vocab_id=vid, drill_type="en_to_de", prompt="p",
                           user_answer="x", is_correct=correct, error_tags=None,
                           latency_ms=1000, ts=ts, on=TODAY - timedelta(days=days_ago))


DE_IDS = {vid for vid, *_ in DE}
FR_IDS = {vid for vid, *_ in FR}


# ---------------------------------------------------------------------------
# Schema and migration
# ---------------------------------------------------------------------------

def test_new_db_has_language_column_defaulting_to_german():
    con = storage.connect(":memory:")
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION >= 6
    assert storage.has_language_column(con)
    con.execute("INSERT INTO vocab_items (de, en) VALUES ('Hund', 'dog')")
    assert con.execute("SELECT language FROM vocab_items").fetchone()[0] == "de"


def test_v6_migration_backfills_german_and_keeps_counts(tmp_path):
    path = tmp_path / "v5.db"
    con = sqlite3.connect(str(path))
    ddl = [d for d in storage._ALL_DDL if d is not storage._DDL_VOCAB_ITEMS]
    con.executescript(_V5_VOCAB_ITEMS + "".join(ddl))
    for vid, de, mit, en in DE:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, source) "
                    "VALUES (?, ?, ?, ?, 'pipeline:t')", (vid, de, mit, en))
    con.execute("INSERT INTO attempts (vocab_id, drill_type, prompt, is_correct, ts, session_id) "
                "VALUES (1, 'en_to_de', 'p', 1, '2026-11-28T10:00:00+00:00', 's1')")
    srs.save_state(con, srs.ReviewState(vocab_id=1, box=2, due_date=TODAY,
                                        introduced_on=TODAY - timedelta(days=3)))
    con.execute("PRAGMA user_version = 5")
    con.commit()
    tables = ("vocab_items", "attempts", "review_state", "examples")
    before = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    state_before = con.execute("SELECT * FROM review_state").fetchall()
    con.close()

    con = storage.connect(path)
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION
    assert {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables} == before
    assert con.execute("SELECT * FROM review_state").fetchall() == state_before
    assert {r[0] for r in con.execute("SELECT language FROM vocab_items")} == {"de"}
    assert con.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_vocab_language'").fetchone()
    storage.init_db(con)                                   # idempotent
    assert storage.schema_version(con) == storage.SCHEMA_VERSION


def test_filter_without_language_column_is_unchanged():
    con = sqlite3.connect(":memory:")
    con.executescript(_V5_VOCAB_ITEMS)
    assert storage.vocab_filter(con, None, None, False) == ("1=1", (), "(all sources)")
    con.executescript("ALTER TABLE vocab_items ADD COLUMN language TEXT NOT NULL DEFAULT 'de';")
    assert storage.vocab_filter(con, None, None, False) == ("1=1 AND v.language = ?", ("de",),
                                                             "(all sources)")
    assert storage.vocab_filter(con, None, None, False, None)[0] == "1=1"


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------

def test_same_word_in_two_languages_does_not_collide():
    con = storage.connect(":memory:")
    storage.init_db(con)
    de_row = {"de": "Chat", "de_mit_artikel": "der Chat", "en": "chat", "af": "", "notes": ""}
    fr_row = {"de": "chat", "de_mit_artikel": "le chat", "en": "cat", "af": "", "notes": ""}
    same_key_fr = dict(de_row, notes="nom")   # same spelling and English as the German row
    assert ingest_export.upsert_vocab_items(con, [de_row], "pipeline:t") == (1, 0)
    assert ingest_export.upsert_vocab_items(con, [fr_row, same_key_fr], "pipeline:t", "fr") == (2, 0)
    rows = con.execute("SELECT de_mit_artikel, notes, language FROM vocab_items ORDER BY id").fetchall()
    assert rows == [("der Chat", "", "de"), ("le chat", "", "fr"), ("der Chat", "nom", "fr")]
    # Re-running is a no-op in each language; the German row is not touched.
    assert ingest_export.upsert_vocab_items(con, [de_row], "pipeline:t") == (0, 0)
    assert ingest_export.upsert_vocab_items(con, [fr_row, same_key_fr], "pipeline:t", "fr") == (0, 0)


def test_upsert_on_db_without_language_column_refuses_other_languages():
    con = sqlite3.connect(":memory:")
    con.executescript(_V5_VOCAB_ITEMS)
    row = {"de": "Hund", "de_mit_artikel": "der Hund", "en": "dog", "af": "", "notes": ""}
    assert ingest_export.upsert_vocab_items(con, [row], "pipeline:t") == (1, 0)
    with pytest.raises(ValueError):
        ingest_export.upsert_vocab_items(con, [row], "pipeline:t", "fr")


# ---------------------------------------------------------------------------
# Queues and the daily plan
# ---------------------------------------------------------------------------

def test_practice_items_follow_the_language():
    con = _db()
    ids = lambda **kw: {it["id"] for it in storage.select_practice_items(
        con, 50, default_pipeline_only=False, seed=1, **kw)}
    assert ids() == DE_IDS
    assert ids(language="fr") == FR_IDS
    assert ids(language=None) == DE_IDS | FR_IDS


def test_due_french_item_never_enters_german_queue():
    con = _db()
    srs.save_state(con, srs.ReviewState(vocab_id=11, box=1, due_date=TODAY - timedelta(days=3),
                                        introduced_on=TODAY - timedelta(days=9)))
    con.commit()
    items = storage.select_practice_items(con, 50, default_pipeline_only=False, today=TODAY)
    assert 11 not in {it["id"] for it in items}
    plan = daily.today_plan(con, today=TODAY)
    assert set(plan.item_ids) <= DE_IDS
    fr_plan = daily.today_plan(con, today=TODAY, language="fr")
    assert fr_plan.review_ids == [11] and set(fr_plan.new_ids) == {12, 13}


def test_api_queue_is_german_only(tmp_path):
    con = _db(tmp_path / "api.db")
    con.close()
    with TestClient(api.create_app(tmp_path / "api.db")) as client:
        r = client.get("/queue")
        assert r.status_code == 200
        assert {it["vocab_id"] for it in r.json()["items"]} <= DE_IDS
        r = client.get("/queue", params={"extra": True, "n": 50})
        assert {it["vocab_id"] for it in r.json()["items"]} <= DE_IDS


# ---------------------------------------------------------------------------
# Stats, weak items, forecast
# ---------------------------------------------------------------------------

def test_stats_and_weak_items_follow_the_language():
    con = _db()
    for _ in range(3):
        _answer(con, 1, True)
        _answer(con, 12, False)          # French item, always wrong
    stats = storage.query_stats(con, CUTOFF, default_pipeline_only=False)
    assert stats["vocab_count"] == 3 and stats["attempts_count"] == 3 and stats["accuracy"] == 1.0
    fr_stats = storage.query_stats(con, CUTOFF, default_pipeline_only=False, language="fr")
    assert fr_stats["vocab_count"] == 3 and fr_stats["accuracy"] == 0.0

    focus = storage.query_focus_metrics(con, CUTOFF, default_pipeline_only=False)
    assert focus["attempts"] == 3 and focus["acc"] == 1.0

    worst = storage.query_worst_items(con, CUTOFF, 10, default_pipeline_only=False)
    assert {w["id"] for w in worst} == DE_IDS
    assert [w["id"] for w in storage.query_worst_items(
        con, CUTOFF, 5, default_pipeline_only=False, language="fr", min_attempts=1)] == [12]

    assert [m["id"] for m in storage.query_most_missed_alltime(con, 5)] == [1]
    assert [m["id"] for m in storage.query_most_missed_alltime(con, 5, language="fr")] == [12]

    assert {r["id"] for r in storage.fetch_vocab_items_all(con, default_pipeline_only=False)} == DE_IDS


def test_review_forecast_follows_the_language():
    con = _db()
    for vid in (1, 11, 12):
        srs.save_state(con, srs.ReviewState(vocab_id=vid, box=1, due_date=TODAY,
                                            introduced_on=TODAY - timedelta(days=2)))
    con.commit()
    de = storage.query_review_schedule(con, today=TODAY)
    assert (de["total"], de["due_today"], de["new"]) == (3, 1, 2)
    fr = storage.query_review_schedule(con, today=TODAY, language="fr")
    assert (fr["total"], fr["due_today"], fr["new"]) == (3, 2, 1)


# ---------------------------------------------------------------------------
# Lexicons and writers
# ---------------------------------------------------------------------------

def test_reader_and_chat_import_lexicons_are_german_only():
    con = _db()
    assert {it["id"] for it in reader.load_items(con)} == DE_IDS
    assert {it["id"] for it in reader.load_items(con, "fr")} == FR_IDS
    terms = chat_import.load_existing_terms(con)
    assert "chat" not in terms and "chien" not in terms
    assert chat_import.term_key("le chat", "fr") == "chat"
    assert "chat" in chat_import.load_existing_terms(con, "fr")


def test_explainer_rows_get_the_explainer_language():
    con = _db()
    exp = explainers.all_explainers()[0]
    assert exp.language == "de"
    vid = explainers.ensure_item(con, exp, exp.exercises[0])
    assert con.execute("SELECT language FROM vocab_items WHERE id = ?", (vid,)).fetchone()[0] == "de"
    fr_exp = explainers.Explainer(slug="x-fr", title="x", summary="", page=exp.page,
                                  instructions={}, exercises=exp.exercises, language="fr")
    vid = explainers.ensure_item(con, fr_exp, exp.exercises[0])
    assert con.execute("SELECT language FROM vocab_items WHERE id = ?", (vid,)).fetchone()[0] == "fr"
