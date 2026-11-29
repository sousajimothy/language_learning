"""Streamlit admin + CLI on the Pi (issue #72): one DB from $GERMAN_PIPELINE_DB,
a busy timeout for the shared file, and the `plan` command.  Temporary DBs only."""

from __future__ import annotations

import importlib
import sqlite3
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import srs, storage
import cli
from cli import app


def _make_db(path: Path) -> Path:
    con = storage.connect(path)
    storage.init_db(con)
    for i, (de, en) in enumerate([("Hund", "dog"), ("Katze", "cat"), ("Haus", "house")], start=1):
        con.execute("INSERT INTO vocab_items (id, de, en, source) VALUES (?, ?, ?, 'pipeline:t')",
                    (i, de, en))
    today = srs.today()
    srs.save_state(con, srs.ReviewState(vocab_id=1, box=1, due_date=today,
                                        introduced_on=today - timedelta(days=3)))
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return _make_db(tmp_path / "german.db")


def test_plan_shows_todays_plan_without_practising(db):
    r = CliRunner().invoke(app, ["plan", "--db", str(db)])
    assert r.exit_code == 0, r.output
    assert "Today’s plan" in r.output
    assert "Reviews:   0 done · 1 left" in r.output
    assert "New words: 0 done · 2 left" in r.output
    assert "3 to go" in r.output
    assert "overdue" not in r.output.lower()
    con = storage.connect(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
    finally:
        con.close()


def test_plan_says_done_for_today(db):
    con = storage.connect(db)
    for vid in (1, 2, 3):
        storage.record_attempt(con, vocab_id=vid, drill_type="en_to_de", prompt="p",
                               user_answer="x", is_correct=True, error_tags="", latency_ms=None)
    con.commit()
    con.close()
    r = CliRunner().invoke(app, ["plan", "--db", str(db)])
    assert r.exit_code == 0 and "Done for today" in r.output


def test_plan_without_a_db_fails_cleanly(tmp_path):
    r = CliRunner().invoke(app, ["plan", "--db", str(tmp_path / "nope.db")])
    assert r.exit_code == 1 and "DB not found" in r.output
    assert not (tmp_path / "nope.db").exists()


def test_cli_and_streamlit_default_to_GERMAN_PIPELINE_DB(monkeypatch, tmp_path):
    target = tmp_path / "data" / "german.db"
    monkeypatch.setenv("GERMAN_PIPELINE_DB", str(target))
    try:
        assert importlib.reload(cli)._DEFAULT_DB == target
        import ui_utils
        assert importlib.reload(ui_utils).DEFAULT_DB == target
    finally:
        monkeypatch.delenv("GERMAN_PIPELINE_DB")
        importlib.reload(cli)
        import ui_utils
        importlib.reload(ui_utils)
    assert cli._DEFAULT_DB == Path("output/german.db")


def test_a_write_waits_for_a_reader_instead_of_failing(db):
    """API write while Streamlit holds a read lock: waits, no 'database is locked'."""
    reader = sqlite3.connect(db, check_same_thread=False)   # released from another thread
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM vocab_items").fetchone()   # SHARED lock held

    def release():
        time.sleep(1.0)
        reader.rollback()

    t = threading.Thread(target=release)
    t.start()
    writer = storage.connect(db)
    try:
        storage.record_attempt(writer, vocab_id=1, drill_type="en_to_de", prompt="dog",
                               user_answer="Hund", is_correct=True, error_tags="", latency_ms=None)
        writer.commit()
    finally:
        writer.close()
        t.join()
        reader.close()
    assert storage.BUSY_TIMEOUT_S >= 10
