"""French enrichment and pronunciation (issue #105). No network calls."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cli import app as cli_app
from german_pipeline import api, enrich, llm, storage, tts


def _db(path=":memory:"):
    con = storage.connect(path)
    storage.init_db(con)
    con.executemany(
        "INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source, language) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "Hund", "der Hund", "dog", "Substantiv, maskulin", "pipeline:t", "de"),
            (10, "école", "école", "", "", "cefr:fr:A1", "fr"),
            (11, "grand", "grand", "big", "", "cefr:fr:A1", "fr"),
            (12, "héros", "héros", "hero", "A2 list", "cefr-fr_b1", "fr"),
            (13, "manger", "manger", "to eat", "", "pipeline:t", "fr"),
        ],
    )
    con.commit()
    return con


def _reply(entries):
    return json.dumps({"items": entries}, ensure_ascii=False)


FR = [
    {"id": 10, "word_type": "noun", "with_article": "la école", "gender": "feminine",
     "plural": "les écoles", "feminine": None, "en": "school", "af": "skool", "notes": "",
     "examples": [{"fr": "Je vais à l'école à pied.", "en": "I walk to school.", "cloze": "l'école"}]},
    {"id": 11, "word_type": "adjective", "with_article": None, "gender": None, "plural": "les grands",
     "feminine": "grande", "en": "big, tall", "af": "groot", "notes": "",
     "examples": [{"fr": "Mon frère est très grand.", "en": "My brother is very tall.", "cloze": "grand"}]},
    {"id": 12, "word_type": "noun", "with_article": "le héros", "gender": "feminine",
     "plural": "les héros", "en": "hero", "notes": "aspirated h: no elision, no liaison",
     "examples": [{"fr": "Le héros sauve la ville.", "en": "The hero saves the town.", "cloze": "Le héros"}]},
    {"id": 13, "word_type": "verb", "with_article": "manger", "plural": None, "en": "to eat",
     "notes": "", "examples": [{"fr": "Nous mangeons à midi.", "en": "We eat at noon.",
                                "cloze": "mangeons"}]},
]


def _fr_items(con):
    return enrich.pending_items(con, language="fr")


# ---------------------------------------------------------------------------
# Prompts and batches
# ---------------------------------------------------------------------------

def test_german_prompt_and_message_are_unchanged():
    assert enrich.system_prompt() is enrich.SYSTEM_PROMPT
    assert enrich.system_prompt("de", afrikaans=True) is enrich.SYSTEM_PROMPT
    msg = json.loads(enrich.user_message([{"id": 1, "de": "Hund", "language": "de", "source": "x:A1"}]))
    assert msg == {"items": [{"id": 1, "de": "Hund", "de_mit_artikel": "", "en": "", "notes": ""}]}


def test_french_prompt_is_built_from_the_profile():
    p = enrich.system_prompt("fr")
    assert "careful French linguist" in p and '"fr": <string>' in p
    assert "(le / la)" in p and '"l\'ami"' in p and '"le héros"' in p
    assert "feminine singular" in p and "A2 when empty" in p
    assert '"af"' not in p                                  # Afrikaans: off by default
    pa = enrich.system_prompt("fr", afrikaans=True)
    assert '"af": <string>' in pa and "Afrikaans translation" in pa
    with pytest.raises(KeyError):
        enrich.system_prompt("xx")


@pytest.mark.parametrize("source, level", [
    ("cefr:fr:A1", "A1"), ("cefr-fr_b1", "B1"), ("pipeline:fr-a2", "A2"), ("x:C1", "C1"),
    ("pipeline:t", None), ("", None), (None, None), ("word_trees", None), ("cefr:fr:A12", None),
])
def test_item_level_comes_from_the_source(source, level):
    assert enrich.item_level({"source": source}) == level


def test_french_message_carries_the_level():
    con = _db()
    msg = json.loads(enrich.user_message(_fr_items(con)[:1]))
    assert msg["items"][0]["level"] == "A1" and msg["items"][0]["de"] == "école"


def test_batches_hold_one_language_german_first():
    con = _db()
    items = enrich.pending_items(con)
    assert [it["language"] for it in items] == ["de", "fr", "fr", "fr", "fr"]
    groups = enrich.batches(list(reversed(items)), 3)
    assert [[it["id"] for it in g] for g in groups] == [[1], [13, 12, 11], [10]]
    assert [it["id"] for it in enrich.pending_items(con, language="de")] == [1]


# ---------------------------------------------------------------------------
# Parsing French replies
# ---------------------------------------------------------------------------

def test_french_reply_fills_article_gender_plural_feminine_and_notes():
    con = _db()
    props, rejected = enrich.parse_response(_reply(FR), _fr_items(con))
    assert rejected == {}
    by = {p.vocab_id: p for p in props}
    ecole = by[10]
    assert ecole.article_form == "l'école"                # elided by the profile
    assert ecole.plural == "les écoles" and ecole.en == "school"
    assert ecole.notes == "noun, feminine"
    assert ecole.af is None                                # Afrikaans not asked for
    assert ecole.examples[0].de == "Je vais à l'école à pied." and ecole.examples[0].cloze == "l'école"
    grand = by[11]
    assert grand.article_form is None and grand.plural is None
    assert grand.notes == "adjective, feminine: grande"
    heros = by[12]
    assert heros.article_form == "le héros"               # aspirated h: no elision
    assert heros.notes == "noun, masculine; aspirated h: no elision, no liaison"
    assert any("does not match" in d for d in heros.dropped)   # gender follows the article
    manger = by[13]
    assert manger.article_form is None and manger.notes is None
    assert manger.examples[0].cloze == "mangeons"


def test_french_l_apostrophe_takes_the_models_gender_and_bad_forms_are_dropped():
    items = [{"id": 1, "language": "fr"}, {"id": 2, "language": "fr"}]
    reply = _reply([
        {"id": 1, "word_type": "noun", "with_article": "l’arbre", "gender": "masculine", "examples": []},
        {"id": 2, "word_type": "noun", "with_article": "arbre", "gender": "neuter", "examples": []},
    ])
    (a, b), _ = enrich.parse_response(reply, items)
    assert (a.article_form, a.notes) == ("l'arbre", "noun, masculine")
    assert (b.article_form, b.notes) == (None, "noun")
    assert any("no French article" in d for d in b.dropped)


def test_afrikaans_only_when_asked():
    con = _db()
    props, _ = enrich.parse_response(_reply(FR), _fr_items(con), afrikaans=True)
    assert {p.vocab_id: p.af for p in props} == {10: "skool", 11: "groot", 12: None, 13: None}


def test_german_reply_has_no_french_fields():
    reply = _reply([{"id": 1, "word_type": "noun", "plural": "die Hunde", "en": "DOG", "notes": "x",
                     "with_article": "le Hund", "examples": []}])
    (p,), _ = enrich.parse_response(reply, [{"id": 1, "language": "de"}])
    assert (p.article_form, p.en, p.af, p.notes) == (None, None, None, None)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _row(con, vid):
    return con.execute("SELECT de_mit_artikel, en, af, notes, plural, word_type FROM vocab_items "
                       "WHERE id = ?", (vid,)).fetchone()


def test_apply_fills_only_empty_or_bare_fields():
    con = _db()
    con.execute("UPDATE vocab_items SET en = 'hero (keep)' WHERE id = 12")
    props, _ = enrich.parse_response(_reply(FR), _fr_items(con), afrikaans=True)
    n_items, n_ex = enrich.apply(con, props)
    assert (n_items, n_ex) == (4, 4)
    assert _row(con, 10) == ("l'école", "school", "skool", "noun, feminine", "les écoles", "noun")
    assert _row(con, 11) == ("grand", "big", "groot", "adjective, feminine: grande", None, "adjective")
    assert _row(con, 12)[:2] == ("le héros", "hero (keep)")
    assert _row(con, 12)[3] == "A2 list · noun, masculine; aspirated h: no elision, no liaison"
    assert _row(con, 13) == ("manger", "to eat", None, "", None, "verb")
    assert con.execute("SELECT de_sentence, cloze FROM examples WHERE vocab_id = 10").fetchall() == [
        ("Je vais à l'école à pied.", "l'école")]
    # Applying again changes nothing (no duplicate notes or examples).
    enrich.apply(con, props)
    assert _row(con, 12)[3].count("aspirated h") == 1
    assert con.execute("SELECT COUNT(*) FROM examples").fetchone()[0] == 4


def test_apply_keeps_a_dictionary_form_that_already_has_an_article():
    con = _db()
    con.execute("UPDATE vocab_items SET de_mit_artikel = 'la école (typo kept)' WHERE id = 10")
    props, _ = enrich.parse_response(_reply(FR[:1]), _fr_items(con)[:1])
    enrich.apply(con, props)
    assert _row(con, 10)[0] == "la école (typo kept)"


def test_german_rows_are_untouched_by_the_french_columns():
    con = _db()
    reply = _reply([{"id": 1, "word_type": "noun", "plural": "die Hunde", "examples": []}])
    props, _ = enrich.parse_response(reply, enrich.pending_items(con, language="de"))
    enrich.apply(con, props)
    assert _row(con, 1) == ("der Hund", "dog", None, "Substantiv, maskulin", "die Hunde", "noun")


def test_run_sends_one_language_per_batch_and_afrikaans_only_for_french():
    con = _db()
    calls = []

    def request(batch, model=None, **kw):
        calls.append(([it["id"] for it in batch], kw))
        entries = [e for e in FR if e["id"] in {it["id"] for it in batch}] or \
            [{"id": 1, "word_type": "noun", "plural": "die Hunde", "examples": []}]
        props, rejected = enrich.parse_response(_reply(entries), batch, **kw)
        return enrich.BatchResult(props, rejected)

    s = enrich.run(con, enrich.pending_items(con), batch_size=2, request=request, afrikaans=True)
    assert calls == [([1], {}), ([10, 11], {"afrikaans": True}), ([12, 13], {"afrikaans": True})]
    assert s.items_written == 5 and enrich.pending_items(con) == []
    assert _row(con, 10)[2] == "skool"


def test_request_batch_uses_the_french_prompt(monkeypatch):
    seen = {}

    def fake_create(**kwargs):
        seen.update(kwargs)
        msg = SimpleNamespace(content=_reply(FR[:1]))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)

    monkeypatch.setattr(llm, "create", fake_create)
    res = enrich.request_batch([{"id": 10, "de": "école", "language": "fr", "source": "cefr:fr:A1"}],
                               afrikaans=True)
    assert seen["messages"][0]["content"] == enrich.system_prompt("fr", afrikaans=True)
    assert json.loads(seen["messages"][1]["content"])["items"][0]["level"] == "A1"
    assert res.proposals[0].article_form == "l'école" and res.proposals[0].af == "skool"


def test_cli_dry_run_by_language(tmp_path):
    path = tmp_path / "fr.db"
    _db(path).close()
    r = CliRunner().invoke(cli_app, ["enrich-vocab", "--db", str(path), "--dry-run", "--language", "fr"])
    assert r.exit_code == 0, r.output
    assert "Pending items      : 4" in r.output
    r = CliRunner().invoke(cli_app, ["enrich-vocab", "--db", str(path), "--dry-run", "--language", "xx"])
    assert r.exit_code == 1


# ---------------------------------------------------------------------------
# Speech
# ---------------------------------------------------------------------------

def test_french_speech_uses_the_french_voice_and_instructions(monkeypatch):
    monkeypatch.delenv("OPENAI_TTS_VOICE", raising=False)
    assert tts.instructions_for("bonjour", "word", "fr").startswith("Tu es une locutrice native du français")
    assert tts.instructions_for("erziehen", "word").startswith("Du bist")      # German unchanged
    assert "Aussprache" in tts.instructions_for("erziehen", "word")
    assert tts.tts_voice("fr") == "marin" and tts.tts_voice() == tts.DEFAULT_TTS_VOICE
    seen = {}

    class Speech:
        def create(self, **kw):
            seen.update(kw)
            return SimpleNamespace(content=b"ID3fr")

    monkeypatch.setattr(llm, "get_client", lambda: SimpleNamespace(audio=SimpleNamespace(speech=Speech())))
    assert tts.openai_synthesize("l'école", "word", "fr") == b"ID3fr"
    assert seen["input"] == "l'école" and seen["instructions"] == tts.instructions_for("x", "word", "fr")


class Synth:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def __call__(self, text, kind, language):
        self.calls.append((text, kind, language))
        if self.fail:
            raise llm.LLMError("no key", "auth")
        return b"ID3" + text.encode()


def test_cached_clip_is_made_once_per_text(tmp_path):
    synth = Synth()
    a = tts.cached_clip("  l'école ", "word", "fr", tmp_path, synth)
    b = tts.cached_clip("l'école", "word", "fr", tmp_path, synth)
    assert a == b == tmp_path / "fr" / tts.audio_name("l'école")
    assert a.read_bytes() == "ID3l'école".encode() and synth.calls == [("l'école", "word", "fr")]
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.parametrize("text, kind, language", [
    ("x", "song", "fr"), ("x", "word", "xx"), ("   ", "word", "fr"), ("x" * 301, "sentence", "fr"),
])
def test_cached_clip_refuses_bad_requests(tmp_path, text, kind, language):
    with pytest.raises(ValueError):
        tts.cached_clip(text, kind, language, tmp_path, Synth())


def test_failed_synthesis_writes_nothing(tmp_path):
    with pytest.raises(llm.LLMError):
        tts.cached_clip("bonjour", "word", "fr", tmp_path, Synth(fail=True))
    assert not list(tmp_path.rglob("*"))


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "fr.db"
    con = _db(path)
    storage.insert_example(con, vocab_id=10, de_sentence="Je vais à l'école.", en_sentence="I go to school.",
                           cloze="l'école")
    con.commit()
    con.close()
    monkeypatch.setenv(api.AUDIO_DIR_ENV, str(tmp_path / "clips"))
    synth = Synth()
    monkeypatch.setattr(tts, "openai_synthesize", synth)
    with TestClient(api.create_app(path)) as c:
        c.synth = synth
        c.clips = tmp_path / "clips"
        yield c


def test_api_reads_the_word_and_the_example_aloud(client):
    r = client.get("/audio/10")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
    assert r.content == "ID3école".encode() and r.headers["cache-control"] == "no-cache"
    r = client.get("/audio/10", params={"kind": "sentence"})
    assert r.content == "ID3Je vais à l'école.".encode()
    client.get("/audio/10")                                 # served from disk the second time
    assert client.synth.calls == [("école", "word", "fr"), ("Je vais à l'école.", "sentence", "fr")]
    assert sorted(p.parent.name for p in client.clips.rglob("*.mp3")) == ["fr", "fr"]
    assert client.get("/audio/1").content == "ID3der Hund".encode()      # German works too
    assert client.synth.calls[-1] == ("der Hund", "word", "de")


def test_api_audio_errors(client, monkeypatch):
    assert client.get("/audio/999").status_code == 404
    r = client.get("/audio/11", params={"kind": "sentence"})
    assert r.status_code == 404 and "no sentence" in r.text
    assert client.get("/audio/10", params={"kind": "song"}).status_code == 422
    monkeypatch.setattr(tts, "openai_synthesize", Synth(fail=True))
    r = client.get("/audio/13")
    assert r.status_code == 503 and "not available" in r.text


def test_phone_feedback_has_listen_buttons_for_other_languages_only():
    js = (ROOT / "phone_app" / "app.js").read_text(encoding="utf-8")
    assert "function listenButton(it, kind)" in js and "if (langCode() === 'de') return null;" in js
    assert "/audio/${it.vocab_id}?kind=${kind}" in js
    assert "listenButton(it, 'word')" in js and "listenButton(it, 'sentence')" in js


def test_clip_cache_is_not_committed():
    assert "output/audio/" in (ROOT / ".gitignore").read_text(encoding="utf-8")
