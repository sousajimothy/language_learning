"""Tests for the vocab backfill (issue #39). No network calls."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import drills, enrich, llm, storage


def _db(path=":memory:"):
    con = storage.connect(path)
    storage.init_db(con)
    con.executemany(
        "INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
        "VALUES (?, ?, ?, ?, ?, 'pipeline:t')",
        [
            (1, "Hund", "der Hund", "dog", "Substantiv, maskulin"),
            (2, "hochladen", "hochladen", "to upload", "Verb"),
            (3, "Wie geht's?", "Wie geht's?", "How are you?", "Satz"),
        ],
    )
    con.commit()
    return con


def _reply(entries):
    return json.dumps({"items": entries}, ensure_ascii=False)


GOOD = [
    {"id": 1, "word_type": "noun", "plural": "die Hunde", "examples": [
        {"de": "Ich sehe den Hund im Park.", "en": "I see the dog in the park.", "cloze": "den Hund"},
        {"de": "Der Hund bellt laut.", "en": "The dog barks loudly.", "cloze": "Der Hund"},
    ]},
    {"id": 2, "word_type": "verb", "plural": "die Hochladen", "examples": [
        {"de": "Ich muss die Datei hochladen.", "en": "I have to upload the file.", "cloze": "hochladen"},
    ]},
    {"id": 3, "word_type": "sentence", "plural": None, "examples": [
        {"de": "Wie geht's?", "en": "How are you?", "cloze": "geht's"},
    ]},
]


# ---------------------------------------------------------------------------
# Parsing / validation
# ---------------------------------------------------------------------------

def test_parse_good_response():
    con = _db()
    items = enrich.pending_items(con)
    props, rejected = enrich.parse_response(_reply(GOOD), items)
    assert rejected == {}
    p1, p2, p3 = props
    assert (p1.word_type, p1.plural, len(p1.examples)) == ("noun", "die Hunde", 2)
    assert p1.examples[0] == enrich.Example("Ich sehe den Hund im Park.",
                                            "I see the dog in the park.", "den Hund")
    assert p2.plural is None                 # plural only kept for nouns
    assert p3.examples == ()                 # no examples for sentences


def test_parse_rejects_missing_and_invalid_items():
    items = [{"id": 1}, {"id": 2}, {"id": 3}]
    reply = _reply([{"id": 1, "word_type": "Noun", "examples": []},
                    {"id": 2, "word_type": "gerund", "examples": []}])
    props, rejected = enrich.parse_response(reply, items)
    assert [p.vocab_id for p in props] == [1]
    assert props[0].word_type == "noun"      # case-normalised
    assert set(rejected) == {2, 3}
    assert "word_type" in rejected[2] and "missing" in rejected[3]


def test_parse_drops_bad_examples_but_keeps_item():
    reply = _reply([{"id": 1, "word_type": "noun", "plural": "null", "examples": [
        {"de": "Ich sehe den Hund.", "en": "x", "cloze": "die Katze"},     # not in sentence
        {"de": "Hund!", "en": "x", "cloze": "Hund"},                        # whole sentence
        {"de": "Wir   füttern den Hund.", "en": "We feed the dog.", "cloze": "den Hund"},
        {"de": "Der Hund schläft.", "en": "x", "cloze": "Der Hund"},
        {"de": "Ein dritter Satz mit dem Hund.", "en": "x", "cloze": "dem Hund"},
    ]}])
    (p,), rejected = enrich.parse_response(reply, [{"id": 1}])
    assert rejected == {}
    assert p.plural is None
    assert [e.de for e in p.examples] == ["Wir füttern den Hund.", "Der Hund schläft."]
    assert len(p.dropped) == 2


def test_parse_tolerates_code_fences_and_raises_on_garbage():
    fenced = "```json\n" + _reply(GOOD[:1]) + "\n```"
    props, _ = enrich.parse_response(fenced, [{"id": 1}])
    assert props[0].word_type == "noun"
    with pytest.raises(ValueError):
        enrich.parse_response('{"nope": 1}', [{"id": 1}])


# ---------------------------------------------------------------------------
# Estimate (dry run)
# ---------------------------------------------------------------------------

def test_estimate_counts_batches_and_cost():
    items = [{"id": i, "de": "Wort", "de_mit_artikel": "", "en": "word", "notes": ""}
             for i in range(45)]
    est = enrich.estimate(items, 20, model="gpt-6-luna")
    assert (est["items"], est["batches"]) == (45, 3)
    assert est["output_tokens"] == 45 * enrich.EST_OUTPUT_TOKENS_PER_ITEM
    expected = (est["input_tokens"] * 0.10 + est["output_tokens"] * 0.50) / 1e6
    assert est["cost_usd"] == pytest.approx(expected)


def test_estimate_unknown_model_needs_prices():
    est = enrich.estimate([{"id": 1}], model="some-future-model")
    assert est["cost_usd"] is None
    est = enrich.estimate([{"id": 1}], model="some-future-model", price_in=1, price_out=2)
    assert est["cost_usd"] > 0


# ---------------------------------------------------------------------------
# Apply / run (resumable, no overwrite)
# ---------------------------------------------------------------------------

def _fake_request(entries_by_id, fail_batches=(), fatal_on=None):
    calls = {"n": 0}

    def request(batch, model=None):
        calls["n"] += 1
        if fatal_on is not None and calls["n"] == fatal_on:
            raise llm.LLMError("no credit", "quota")
        if calls["n"] in fail_batches:
            raise llm.LLMError("garbled reply", "unknown")
        reply = _reply([entries_by_id[it["id"]] for it in batch if it["id"] in entries_by_id])
        props, rejected = enrich.parse_response(reply, batch)
        return enrich.BatchResult(props, rejected, input_tokens=100, output_tokens=50)

    request.calls = calls
    return request


def test_run_writes_and_is_resumable():
    con = _db()
    by_id = {e["id"]: e for e in GOOD}
    # item 2 missing from the reply: stays pending
    req = _fake_request({k: v for k, v in by_id.items() if k != 2})
    s = enrich.run(con, enrich.pending_items(con), batch_size=2, request=req)
    assert (s.items_written, s.examples_written, s.batches) == (2, 2, 2)
    assert set(s.rejected) == {2}
    row = con.execute("SELECT word_type, plural, enriched_at FROM vocab_items WHERE id=1").fetchone()
    assert row[0] == "noun" and row[1] == "die Hunde" and row[2]
    ex = con.execute("SELECT de_sentence, en_sentence, style_tag, cloze FROM examples "
                     "WHERE vocab_id=1 ORDER BY id").fetchall()
    assert ex[0] == ("Ich sehe den Hund im Park.", "I see the dog in the park.", "llm", "den Hund")

    # Second run only sees item 2, and doesn't touch the others
    assert [it["id"] for it in enrich.pending_items(con)] == [2]
    s2 = enrich.run(con, enrich.pending_items(con), request=_fake_request(by_id))
    assert s2.items_written == 1
    assert enrich.pending_items(con) == []
    assert con.execute("SELECT COUNT(*) FROM examples").fetchone()[0] == 3


def test_apply_never_overwrites_existing_values_or_duplicates_examples():
    con = _db()
    con.execute("UPDATE vocab_items SET word_type='Nomen', plural='die Hünde' WHERE id=1")
    con.execute("INSERT INTO examples (vocab_id, de_sentence) VALUES (1, 'Der Hund bellt laut.')")
    props, _ = enrich.parse_response(_reply(GOOD[:1]), [{"id": 1}])
    n_items, n_ex = enrich.apply(con, props)
    assert (n_items, n_ex) == (1, 1)
    assert con.execute("SELECT word_type, plural FROM vocab_items WHERE id=1").fetchone() == \
        ("Nomen", "die Hünde")


def test_failed_batch_keeps_progress_and_fatal_error_stops():
    con = _db()
    by_id = {e["id"]: e for e in GOOD}
    s = enrich.run(con, enrich.pending_items(con), batch_size=1,
                   request=_fake_request(by_id, fail_batches=(2,)))
    assert s.items_written == 2 and len(s.failed_batches) == 1 and s.stopped is None
    assert [it["id"] for it in enrich.pending_items(con)] == [2]

    con2 = _db()
    req = _fake_request(by_id, fatal_on=2)
    s2 = enrich.run(con2, enrich.pending_items(con2), batch_size=1, request=req)
    assert s2.items_written == 1 and s2.stopped == "no credit"
    assert req.calls["n"] == 2                       # no requests after the fatal one
    assert [it["id"] for it in enrich.pending_items(con2)] == [2, 3]


def test_request_batch_goes_through_llm_create(monkeypatch):
    seen = {}

    def fake_create(**kwargs):
        seen.update(kwargs)
        msg = SimpleNamespace(content=_reply(GOOD[:1]))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)],
                               usage=SimpleNamespace(prompt_tokens=321, completion_tokens=123))

    monkeypatch.setattr(llm, "create", fake_create)
    res = enrich.request_batch([{"id": 1, "de": "Hund"}])
    assert seen["response_format"] == {"type": "json_object"}
    assert seen["messages"][0]["content"] == enrich.SYSTEM_PROMPT
    assert (res.input_tokens, res.output_tokens) == (321, 123)
    assert res.proposals[0].plural == "die Hunde"

    monkeypatch.setattr(llm, "create", lambda **kw: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="not json"))], usage=None))
    with pytest.raises(llm.LLMError):
        enrich.request_batch([{"id": 1}])


# ---------------------------------------------------------------------------
# Migration v2 and read-only dry run
# ---------------------------------------------------------------------------

def _v1_db(path: Path):
    con = sqlite3.connect(str(path))
    con.executescript(
        "CREATE TABLE vocab_items (id INTEGER PRIMARY KEY, de TEXT, de_mit_artikel TEXT, "
        "en TEXT, af TEXT, notes TEXT, word_type TEXT, lemma TEXT, created_at TEXT, source TEXT);"
        "CREATE TABLE examples (id INTEGER PRIMARY KEY, vocab_id INTEGER NOT NULL, "
        "de_sentence TEXT, en_sentence TEXT, af_sentence TEXT, difficulty INTEGER, style_tag TEXT);"
        "INSERT INTO vocab_items (id, de, en, source) VALUES (1, 'Hund', 'dog', 'pipeline:t');"
        "PRAGMA user_version = 1;"
    )
    con.commit()
    con.close()


def test_migration_v2_adds_columns(tmp_path):
    path = tmp_path / "v1.db"
    _v1_db(path)
    con = storage.connect(path)
    assert [it["id"] for it in enrich.pending_items(con)] == [1]   # works before migrating
    storage.init_db(con)
    assert storage.schema_version(con) == storage.SCHEMA_VERSION
    vcols = {r[1] for r in con.execute("PRAGMA table_info(vocab_items)")}
    ecols = {r[1] for r in con.execute("PRAGMA table_info(examples)")}
    assert {"plural", "enriched_at"} <= vcols and "cloze" in ecols
    storage.init_db(con)                                  # idempotent
    assert storage.schema_version(con) == storage.SCHEMA_VERSION


def test_cli_dry_run_is_read_only(tmp_path):
    from typer.testing import CliRunner
    from cli import app

    path = tmp_path / "v1.db"
    _v1_db(path)
    before = path.read_bytes()
    r = CliRunner().invoke(app, ["enrich-vocab", "--db", str(path), "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "Pending items      : 1" in r.output
    assert path.read_bytes() == before                    # not migrated, not written
    assert not (tmp_path / "backups").exists()


# ---------------------------------------------------------------------------
# Gap-fill drill uses the examples
# ---------------------------------------------------------------------------

def test_cloze_falls_back_to_example_for_single_words():
    item = {"id": 1, "de": "Hund", "de_mit_artikel": "der Hund", "en": "dog",
            "examples": [{"de": "Ich sehe den Hund im Park.", "cloze": "den hund"}]}
    assert drills._make_cloze_from_item(item) is None
    prompt, gold = drills._make_cloze(item)
    assert prompt == "Ich sehe ____ im Park.\n  (dog)"
    assert gold == "den Hund"                              # casing from the sentence


def test_cloze_skips_unusable_examples_and_prefers_own_sentence():
    item = {"de": "Hund", "en": "dog", "examples": [
        {"de": "Hund.", "cloze": "Hund"},                      # nothing left after blanking
        {"de": "Ein Satz.", "cloze": "Katze"},                  # target absent
    ]}
    assert drills._make_cloze(item) is None
    own = {"de": "Ich habe das Buch gelesen.", "de_mit_artikel": "das Buch", "en": "the book",
           "examples": [{"de": "Das Buch ist gut.", "cloze": "Das Buch"}]}
    assert drills._make_cloze(own)[0].startswith("Ich habe ____ gelesen.")


def test_practice_selection_attaches_examples_and_offers_cloze():
    con = _db()
    props, _ = enrich.parse_response(_reply(GOOD), enrich.pending_items(con))
    enrich.apply(con, props)
    con.commit()
    items = {it["id"]: it for it in storage.select_practice_items(con, 10, seed=1)}
    assert [e["cloze"] for e in items[1]["examples"]] == ["den Hund", "Der Hund"]
    assert items[3]["examples"] == []
    import random
    res = drills.pick_drill_with_pool(items[2], list(items.values()), random.Random(0), {"cloze"})
    assert res is not None and res[0] == "cloze"
    assert res[2] == "hochladen" and "____" in res[1]
