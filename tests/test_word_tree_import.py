"""Tests for importing the word-tree verbs as practice items (issue #30)."""

from __future__ import annotations

import copy
import random
import re
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import drills, srs, storage, word_trees

DATA = {
    "trees": [
        {"id": "stehen", "verb": "stehen", "en": "to stand", "branches": [
            {"word": "aufstehen", "prefix": "auf", "type": "sep", "en": "to get up",
             "level": "A1", "perf": "ist aufgestanden",
             "ex": {"de": "Am Wochenende {stehe} ich erst um zehn Uhr {auf}.",
                    "en": "At the weekend I don't get up until ten."}},
            {"word": "verstehen", "prefix": "ver", "type": "insep", "en": "to understand",
             "level": "A1", "perf": "hat verstanden",
             "ex": {"de": "{Verstehst} du mich?", "en": "Do you understand me?"}},
        ]},
        {"id": "halten", "verb": "halten", "en": "to hold", "branches": [
            {"word": "verhalten", "prefix": "ver", "type": "insep", "refl": True,
             "en": "to behave", "level": "B1", "perf": "hat sich verhalten",
             "ex": {"de": "Er hat sich gut {verhalten}.", "en": "He behaved well."}},
        ]},
    ],
    "prefixes": {},
}


def _db(path=":memory:"):
    con = storage.connect(path)
    storage.init_db(con)
    return con


def _vocab(con):
    return con.execute(
        "SELECT id, de, de_mit_artikel, en, notes, word_type, lemma, source, enriched_at "
        "FROM vocab_items ORDER BY id").fetchall()


def _examples(con):
    return con.execute(
        "SELECT vocab_id, de_sentence, en_sentence, cloze, difficulty, style_tag "
        "FROM examples ORDER BY vocab_id, id").fetchall()


# ---------------------------------------------------------------------------
# Rows from data.js
# ---------------------------------------------------------------------------

def test_split_braces_joins_separable_parts():
    assert word_trees.split_braces("Am Wochenende {stehe} ich um zehn Uhr {auf}.") == (
        "Am Wochenende stehe ich um zehn Uhr auf.", "stehe … auf")
    assert word_trees.split_braces("{Verstehst} du mich?") == ("Verstehst du mich?", "Verstehst")
    assert word_trees.split_braces("Kein Verb markiert.") == ("Kein Verb markiert.", None)


def test_vocab_rows_fields():
    rows = {r["lemma"]: r for r in word_trees.vocab_rows(DATA)}
    up = rows["aufstehen"]
    assert (up["de"], up["de_mit_artikel"], up["en"], up["word_type"]) == (
        "aufstehen", "aufstehen", "to get up", "verb")
    assert up["notes"] == "Verb, trennbar (auf-) · Perfekt: ist aufgestanden · A1"
    assert up["example"] == {"de": "Am Wochenende stehe ich erst um zehn Uhr auf.",
                             "en": "At the weekend I don't get up until ten.",
                             "cloze": "stehe … auf", "difficulty": 1}
    beh = rows["verhalten"]
    assert beh["de"] == "sich verhalten"
    assert beh["notes"].startswith("Reflexives Verb, untrennbar (ver-)")
    assert beh["example"]["difficulty"] == 3


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def test_import_inserts_under_word_trees_source():
    con = _db()
    rep = word_trees.import_vocab(con, word_trees.vocab_rows(DATA))
    assert rep.inserted == ["aufstehen", "verstehen", "sich verhalten"]
    assert rep.updated == [] and rep.unchanged == 0
    vocab = _vocab(con)
    assert {v[7] for v in vocab} == {"word_trees"}
    assert all(v[5] == "verb" and v[8] for v in vocab)      # word_type, enriched_at
    ex = _examples(con)
    assert [e[3] for e in ex] == ["stehe … auf", "Verstehst", "verhalten"]
    assert {e[5] for e in ex} == {"word_trees"}


def test_reimport_is_idempotent():
    con = _db()
    rows = word_trees.vocab_rows(DATA)
    word_trees.import_vocab(con, rows)
    before = (_vocab(con), _examples(con))
    rep = word_trees.import_vocab(con, word_trees.vocab_rows(DATA))
    assert rep.inserted == [] and rep.updated == [] and rep.unchanged == 3
    assert (_vocab(con), _examples(con)) == before


def test_reimport_updates_changed_entries_in_place():
    con = _db()
    word_trees.import_vocab(con, word_trees.vocab_rows(DATA))
    ids = {v[6]: v[0] for v in _vocab(con)}
    # Practice history must survive an update.
    storage.record_attempt(con, vocab_id=ids["verstehen"], drill_type="en_to_de",
                           prompt="p", user_answer="verstehen", is_correct=True,
                           error_tags="", latency_ms=None, on=date(2026, 1, 1))

    data = copy.deepcopy(DATA)
    data["trees"][0]["branches"][1]["en"] = "to understand / grasp"
    data["trees"][0]["branches"][0]["ex"]["de"] = "Wann {stehst} du {auf}?"
    rep = word_trees.import_vocab(con, word_trees.vocab_rows(data))
    assert sorted(rep.updated) == ["aufstehen", "verstehen"] and rep.unchanged == 1
    assert rep.inserted == []

    vocab = {v[6]: v for v in _vocab(con)}
    assert vocab["verstehen"][0] == ids["verstehen"]
    assert vocab["verstehen"][3] == "to understand / grasp"
    ex = [e for e in _examples(con) if e[0] == ids["aufstehen"]]
    assert ex == [(ids["aufstehen"], "Wann stehst du auf?", "At the weekend I don't get up until ten.",
                   "stehst … auf", 1, "word_trees")]
    assert con.execute("SELECT COUNT(*) FROM review_state WHERE vocab_id = ?",
                       (ids["verstehen"],)).fetchone()[0] == 1


def test_dry_run_writes_nothing_and_reports_missing_and_overlaps():
    con = _db()
    con.execute("INSERT INTO vocab_items (de, de_mit_artikel, en, source) "
                "VALUES ('verstehen', 'verstehen', 'to understand', 'pipeline:x')")
    con.commit()
    word_trees.import_vocab(con, word_trees.vocab_rows(DATA))
    data = copy.deepcopy(DATA)
    del data["trees"][1]                                      # verhalten removed
    data["trees"][0]["branches"].append(
        {"word": "bestehen", "prefix": "be", "type": "insep", "en": "to pass", "level": "B1"})
    before = (_vocab(con), _examples(con))
    rep = word_trees.import_vocab(con, word_trees.vocab_rows(data), dry_run=True)
    assert rep.inserted == ["bestehen"] and rep.unchanged == 2
    assert rep.missing == ["verhalten"]
    assert rep.elsewhere == [("verstehen", "pipeline:x")]
    assert (_vocab(con), _examples(con)) == before
    # A verb without an example still imports (no examples row).
    word_trees.import_vocab(con, word_trees.vocab_rows(data))
    best = con.execute("SELECT id FROM vocab_items WHERE lemma = 'bestehen'").fetchone()[0]
    assert con.execute("SELECT COUNT(*) FROM examples WHERE vocab_id = ?", (best,)).fetchone()[0] == 0
    # Removed verbs are kept.
    assert con.execute("SELECT COUNT(*) FROM vocab_items WHERE lemma = 'verhalten'").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# Gap-fill and Practice
# ---------------------------------------------------------------------------

def test_two_part_gap_for_separable_verb():
    item = {"en": "to get up", "examples": [
        {"de": "Am Wochenende stehe ich erst um zehn Uhr auf.", "cloze": "stehe … auf"}]}
    prompt, gold = drills._make_cloze(item)
    assert prompt == "Am Wochenende ____ ich erst um zehn Uhr ____.\n  (to get up, 2 words)"
    assert gold == "stehe auf"


def test_two_part_gap_matches_whole_words_in_order():
    # "auf" inside "darauf" must not be taken for the separated prefix.
    item = {"en": "to depend", "examples": [
        {"de": "Es kommt darauf an.", "cloze": "kommt … an"}]}
    assert drills._make_cloze(item) == ("Es ____ darauf ____.\n  (to depend, 2 words)", "kommt an")
    missing = {"en": "x", "examples": [{"de": "Es kommt darauf.", "cloze": "kommt … an"}]}
    assert drills._make_cloze(missing) is None


def test_every_real_word_tree_example_gives_the_marked_gap():
    """Each verb in data.js gets a gap-fill whose blanks are exactly its {braces}."""
    if not shutil.which("node"):
        pytest.skip("node not installed")
    data = word_trees.load_data()
    marked = {b["word"]: b["ex"]["de"] for t in data["trees"] for b in t["branches"] if b.get("ex")}
    rows = word_trees.vocab_rows(data)
    assert len(rows) == 127
    for r in rows:
        prompt, gold = drills._make_cloze({"en": r["en"], "examples": [r["example"]]})
        sentence = prompt.split("\n")[0]
        parts = re.findall(r"\{([^{}]*)\}", marked[r["lemma"]])
        assert sentence == re.sub(r"\{[^{}]*\}", "____", marked[r["lemma"]]), r["lemma"]
        assert gold == " ".join(parts), r["lemma"]


def test_imported_verbs_show_up_in_practice_via_shared_schedule():
    con = _db()
    word_trees.import_vocab(con, word_trees.vocab_rows(DATA))
    items = storage.select_practice_items(con, 10, source="word_trees", seed=1)
    assert {it["de"] for it in items} == {"aufstehen", "verstehen", "sich verhalten"}
    assert all(it["examples"] for it in items)
    up = next(it for it in items if it["de"] == "aufstehen")
    res = drills.pick_drill_with_pool(up, items, random.Random(0), {"cloze"})
    assert res[0] == "cloze" and res[2] == "stehe auf"

    # Answering puts the item on the review schedule; once due it comes first.
    storage.record_attempt(con, vocab_id=up["id"], drill_type="cloze", prompt=res[1],
                           user_answer="stehe auf", is_correct=True, error_tags="",
                           latency_ms=None, on=date(2026, 1, 1))
    due = con.execute("SELECT due_date FROM review_state WHERE vocab_id = ?",
                      (up["id"],)).fetchone()[0]
    later = date.fromisoformat(due)
    items = storage.select_practice_items(con, 10, source="word_trees", today=later)
    assert items[0]["id"] == up["id"] and items[0]["due"]
    # They are also in the all-sources queue.
    all_items = storage.select_practice_items(con, 10, default_pipeline_only=False, today=later)
    assert all_items[0]["id"] == up["id"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_dry_run_then_import_then_rerun(tmp_path, monkeypatch):
    import cli
    real_rows = word_trees.vocab_rows
    monkeypatch.setattr(word_trees, "vocab_rows", lambda data=None: real_rows(DATA))
    db = tmp_path / "t.db"
    con = _db(db)
    con.close()
    runner = CliRunner()

    before = db.read_bytes()
    res = runner.invoke(cli.app, ["import-word-trees", "--db", str(db), "--dry-run"])
    assert res.exit_code == 0, res.output
    assert "Would insert : 3" in res.output and "+ sich verhalten" in res.output
    assert db.read_bytes() == before

    res = runner.invoke(cli.app, ["import-word-trees", "--db", str(db)])
    assert res.exit_code == 0, res.output
    assert "Inserted     : 3" in res.output
    assert list((tmp_path / "backups").glob("t_*_before-word-trees.db"))

    res = runner.invoke(cli.app, ["import-word-trees", "--db", str(db), "--no-backup"])
    assert res.exit_code == 0, res.output
    assert "Inserted     : 0" in res.output and "Unchanged    : 3" in res.output
    con = storage.connect(db)
    assert con.execute("SELECT COUNT(*) FROM vocab_items WHERE source='word_trees'").fetchone()[0] == 3
    assert con.execute("SELECT source, inserted FROM imports").fetchall() == [("word_trees", 3)]
    con.close()
