"""
Tests for german_pipeline.chat_import (no network: the LLM call is injected).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import chat_import as ci  # noqa: E402
from german_pipeline import ingest_export, storage  # noqa: E402

TUTOR = "Tina Tutor"
ME = "Max Learner"

# Roughly what copying a Teams chat produces: names, avatar initials, times, "Edited".
PASTE = """
TT
Tina Tutor
provisorisch hergerichtet
weniger besitzen
Max Learner 7:52 AM
besitzen --> haben
Tina Tutor
PFAS
der Untersetzer
Hallo Tina. Kann ich dich anrufen?
ja 7:54 AM
Edited
schweinekalt
Shrinkflation
Yesterday
[10:15 AM] Tina Tutor
deckeln
Tabaksteuer
Zuckersteuer
28.11.2026 09:10
deckeln
gestern
"""


# ── preclean ──────────────────────────────────────────────────────────────────

def test_preclean_drops_ui_clutter_and_tracks_speakers():
    lines = ci.preclean(PASTE, me=ME, tutor=TUTOR)
    texts = [l.text for l in lines]
    assert "TT" not in texts                      # avatar initials
    assert "Edited" not in texts
    assert "Yesterday" not in texts
    assert "28.11.2026 09:10" not in texts
    assert TUTOR not in texts and ME not in texts  # speaker headers
    assert "ja" in texts                           # trailing time stripped, text kept
    assert texts.count("deckeln") == 1             # exact duplicates collapsed
    assert "gestern" in texts                      # German day word may be vocab: kept
    speakers = {l.text: l.speaker for l in lines}
    assert speakers["provisorisch hergerichtet"] == "tutor"
    assert speakers["besitzen --> haben"] == "me"
    assert speakers["der Untersetzer"] == "tutor"
    assert speakers["deckeln"] == "tutor"          # from the [10:15 AM] Name header


def test_preclean_without_names_keeps_everything_learnable():
    lines = ci.preclean("der Untersetzer\n\n  deckeln  \n7:54 AM\n")
    assert [l.text for l in lines] == ["der Untersetzer", "deckeln"]
    assert all(l.speaker is None for l in lines)


# ── triage parsing ────────────────────────────────────────────────────────────

def _lines(*texts):
    return [ci.ChatLine(t, "tutor") for t in texts]


def test_parse_triage_response_normalises_and_defends():
    lines = _lines("der Untersetzer", "Hallo, kann ich dich anrufen?", "besitzen --> haben", "Die lIste abhaken")
    raw = json.dumps({"items": [
        {"id": 0, "kind": "word", "learn": True, "german": "der Untersetzer", "note": ""},
        {"id": 1, "kind": "chat", "learn": True, "german": "x", "note": ""},          # learn forced off
        {"id": 2, "kind": "definition", "learn": True, "german": "besitzen", "note": "≈ haben"},
        # id 3 missing → kept, unclassified, not learned
    ]})
    items = ci.parse_triage_response(raw, lines)
    assert [i.kind for i in items] == ["word", "chat", "definition", "phrase"]
    assert [i.learn for i in items] == [True, False, True, False]
    assert items[2].german == "besitzen" and items[2].note == "≈ haben"
    assert items[3].german == "Die lIste abhaken" and "check" in items[3].note


def test_parse_triage_response_handles_garbage_and_unknown_kinds():
    lines = _lines("schweinekalt")
    assert ci.parse_triage_response("not json", lines)[0].learn is False
    item = ci.parse_triage_response('{"items":[{"id":0,"kind":"adjective","learn":true,"german":""}]}', lines)[0]
    assert item.kind == "phrase" and item.learn is True and item.german == "schweinekalt"


def test_triage_batches_and_offsets_ids():
    lines = _lines(*[f"Wort{i}" for i in range(5)])
    calls = []

    def fake_complete(system, user):
        ids = [int(row.split(" ", 1)[0]) for row in user.splitlines()]
        calls.append(ids)
        return json.dumps({"items": [{"id": i, "kind": "word", "learn": True, "german": f"Wort{i}"} for i in ids]})

    items = ci.triage(lines, complete=fake_complete, batch_size=2)
    assert calls == [[0, 1], [2, 3], [4]]
    assert [i.german for i in items] == [f"Wort{i}" for i in range(5)]
    assert all(i.learn for i in items)


def test_format_triage_input_tags_speakers():
    text = ci.format_triage_input([ci.ChatLine("ja", "me"), ci.ChatLine("PFAS", None)], offset=3)
    assert text.splitlines() == ["3 [me] ja", "4 [?] PFAS"]


# ── duplicates ────────────────────────────────────────────────────────────────

def test_term_key_ignores_articles_sich_case_and_punctuation():
    assert ci.term_key("Der Untersetzer") == ci.term_key("untersetzer")
    assert ci.term_key("sich verabschieden") == "verabschieden"
    assert ci.term_key("„Ins kalte Wasser springen“") == "ins kalte wasser springen"


def _db_with(*rows):
    con = sqlite3.connect(":memory:")
    storage.init_db(con)
    ingest_export.upsert_vocab_items(con, [dict(de=de, de_mit_artikel=art, en=en, af="", notes="") for de, art, en in rows], "test")
    return con


def test_mark_duplicates_against_db():
    con = _db_with(("Untersetzer", "der Untersetzer", "coaster"))
    items = [
        ci.TriageItem("der Untersetzer", "tutor", "word", True, "der Untersetzer"),
        ci.TriageItem("deckeln", "tutor", "word", True, "deckeln"),
    ]
    ci.mark_duplicates(items, ci.load_existing_terms(con))
    assert items[0].in_db and not items[0].learn and items[0].db_match == "der Untersetzer"
    assert not items[1].in_db and items[1].learn


# ── build rows + real upsert ──────────────────────────────────────────────────

def test_build_rows_merges_enrichment_and_notes_then_upserts():
    approved = [
        ci.TriageItem("besitzen --> haben", "me", "definition", True, "besitzen", "≈ haben"),
        ci.TriageItem("deckeln", "tutor", "word", True, "deckeln", "said about prices"),
    ]
    enriched = [
        {"deutsch": "besitzen", "deutsch_mit_artikel": "besitzen", "englisch": "to own", "afrikaans": "besit", "hinweise": "Verb"},
        {"deutsch": "deckeln", "deutsch_mit_artikel": "deckeln", "englisch": "to cap", "afrikaans": "beperk", "hinweise": "Verb"},
    ]
    rows = ci.build_rows(approved, enriched)
    assert rows[0]["notes"] == "Verb · ≈ haben"
    assert rows[1]["notes"] == "Verb · Tutor chat: said about prices"
    assert rows[1]["en"] == "to cap"

    con = _db_with()
    inserted, updated = ingest_export.upsert_vocab_items(con, rows, "pipeline:teams_test")
    assert (inserted, updated) == (2, 0)


def test_build_rows_falls_back_to_matching_by_german_when_lengths_differ():
    approved = [ci.TriageItem("a", None, "word", True, "die Tabaksteuer"), ci.TriageItem("b", None, "word", True, "deckeln")]
    enriched = [{"deutsch": "deckeln", "englisch": "to cap"}]
    rows = ci.build_rows(approved, enriched)
    assert rows[0]["de"] == "die Tabaksteuer" and rows[0]["en"] == ""
    assert rows[1]["en"] == "to cap"


def test_summarize_counts_kinds():
    items = [ci.TriageItem("x", None, k, False, "") for k in ("word", "word", "chat")]
    assert ci.summarize(items) == {"word": 2, "chat": 1}
