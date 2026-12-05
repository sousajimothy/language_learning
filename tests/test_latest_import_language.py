"""The latest import per language in Report, Export Pack and the CLI (issue #131).

Temporary DBs only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)   # AppTest resolves page paths from the repo root

from cli import app
from german_pipeline import storage
import ui_utils

DE_IDS = range(1, 7)
FR_IDS = range(31, 37)


@pytest.fixture
def db(tmp_path):
    """German file imported last, French file before it; wrong answers on both."""
    path = tmp_path / "latest.db"
    con = storage.connect(path)
    storage.init_db(con)
    for i in DE_IDS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                    "VALUES (?, ?, ?, ?, 'Substantiv', 'pipeline:de-file')",
                    (i, f"Wort{i}", f"das Wort{i}", f"word{i}"))
    for i in FR_IDS:
        con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source, language) "
                    "VALUES (?, ?, ?, ?, 'noun, masculine', 'pipeline:fr-file', 'fr')",
                    (i, f"mot{i}", f"le mot{i}", f"word{i}"))
    for ts, src in (("2026-12-01T10:00:00+00:00", "pipeline:fr-file"),
                    ("2026-12-02T10:00:00+00:00", "pipeline:de-file")):
        storage.record_import(con, ts=ts, file_path=src, file_mtime=None, file_hash=None,
                              format="tsv", source=src, rows_read=6, inserted=6, updated=0,
                              skipped=0)
    con.commit()
    for vid in (*DE_IDS, *FR_IDS):
        for correct in (False, False, True):
            storage.record_attempt(con, vocab_id=vid, drill_type="en_to_de", prompt="p",
                                   user_answer="x", is_correct=correct, error_tags="",
                                   latency_ms=900, session_id="s1")
    con.close()
    return path


def _cli(*args):
    r = CliRunner().invoke(app, list(args))
    assert r.exit_code == 0, r.output
    return r.output


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", ["stats", "report"])
def test_cli_defaults_to_german_and_the_latest_german_file(db, cmd):
    out = _cli(cmd, "--db", str(db))
    same = _cli(cmd, "--db", str(db), "--language", "de")
    assert "Using source: pipeline:de-file" in out and "Language:" not in out
    assert out == same


def test_cli_report_in_french_uses_the_latest_french_file(db):
    out = _cli("report", "--db", str(db), "--language", "fr")
    assert "Language: French" in out and "Using source: pipeline:fr-file" in out
    assert "le mot31" in out and "das Wort1" not in out
    de = _cli("report", "--db", str(db))
    assert "das Wort1" in de and "le mot31" not in de


def test_cli_stats_in_french(db):
    out = _cli("stats", "--db", str(db), "--language", "fr")
    assert "Using source: pipeline:fr-file" in out and "Language: French" in out


def test_cli_export_pack_in_french(db, tmp_path):
    out_dir = tmp_path / "packs"
    _cli("export-pack", "--db", str(db), "--language", "fr", "--out-dir", str(out_dir),
         "--min-attempts", "1")
    (tsv,) = out_dir.glob("study_pack_*.tsv")
    text = tsv.read_text(encoding="utf-8")
    assert "le mot31" in text and "Wort" not in text


def test_cli_global_scope_keeps_the_language(db, tmp_path):
    out_dir = tmp_path / "packs"
    _cli("export-pack", "--db", str(db), "--language", "fr", "--out-dir", str(out_dir),
         "--min-attempts", "1", "--alltime-scope", "global")
    (tsv,) = out_dir.glob("study_pack_*.tsv")
    assert "Wort" not in tsv.read_text(encoding="utf-8")


@pytest.mark.parametrize("cmd", ["stats", "report", "export-pack"])
def test_cli_unknown_language_is_refused(db, cmd):
    r = CliRunner().invoke(app, [cmd, "--db", str(db), "--language", "xx"])
    assert r.exit_code == 1 and "Unknown language 'xx'" in r.output


# ---------------------------------------------------------------------------
# Streamlit
# ---------------------------------------------------------------------------

def _page(path: str, db: Path, language: str | None = None) -> AppTest:
    at = AppTest.from_file(path, default_timeout=30)
    at.session_state["db_path"] = str(db)
    if language:
        at.session_state[ui_utils.LANGUAGE_KEY] = language
    at.run()
    assert not at.exception, at.exception
    return at


def _text(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def _frames(at: AppTest) -> list:
    return [d.value for d in at.dataframe]


def test_report_page_follows_the_language(db):
    de = _page("pages/5_Report.py", db)
    fr = _page("pages/5_Report.py", db, "fr")
    assert "Report · German" in _text(de) and "Report · French" in _text(fr)
    de_words = {w for f in _frames(de) if "German" in f.columns for w in f["German"]}
    fr_words = {w for f in _frames(fr) if "French" in f.columns for w in f["French"]}
    assert fr_words and all(w.startswith("le mot") for w in fr_words)
    assert de_words and all("Wort" in w for w in de_words)
    # The "Most missed" section renders (it read a missing 'en' column before #131).
    assert any("Most Missed" in m for m in (x.value for x in fr.markdown))
    assert any("English" in f.columns and "Times missed" in f.columns for f in _frames(fr))


def test_export_pack_page_follows_the_language(db):
    at = _page("pages/6_Export_Pack.py", db, "fr")
    assert "Export Pack · French" in _text(at)
    next(n for n in at.number_input if n.label == "Min attempts required").set_value(1)
    next(b for b in at.button if b.label.startswith("Generate")).click().run()
    assert not at.exception, at.exception
    words = {w for f in _frames(at) if "French" in f.columns for w in f["French"]}
    assert words and all(w.startswith("le mot") for w in words)
