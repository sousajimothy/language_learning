"""Language check for on-demand clips (issue #133). Fake speech and fake transcription only."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, llm, storage, tts


class Synth:
    """Numbered clips: b"ID3 1 <text>", b"ID3 2 <text>", ..."""

    def __init__(self, fail_after: int | None = None):
        self.calls = []
        self.fail_after = fail_after

    def __call__(self, text, kind, language):
        self.calls.append((text, kind, language))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise llm.LLMError("timeout", "network")
        return f"ID3 {len(self.calls)} {text}".encode()


class Check:
    """Hears the clip's text, or what *heard* says for each attempt (1, 2, ...)."""

    def __init__(self, heard: dict[int, str] | None = None, fail: bool = False):
        self.heard = heard or {}
        self.fail = fail
        self.calls = []

    def __call__(self, text, kind, language, audio):
        self.calls.append((text, kind, language, audio))
        if self.fail:
            raise llm.LLMError("no key", "auth")
        attempt = int(audio.split()[1])
        heard = self.heard.get(attempt, text)
        return tts.clip_score(text, kind, heard), heard


# ---------------------------------------------------------------------------
# Comparing what was heard with the text
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, heard", [
    ("l'école", "L'école."), ("das Haus", "Das Haus!"), ("die Straße", "die Strasse"),
    ("le garçon", "Le  garçon"),
])
def test_a_word_matches_when_heard_the_same(text, heard):
    assert tts.clip_score(text, "word", heard) == 1.0


@pytest.mark.parametrize("text, heard", [
    ("l'école", "la escuela"), ("bekommen", "become"), ("le garçon", "le garcon"),
])
def test_a_word_does_not_match_otherwise(text, heard):
    assert tts.clip_score(text, "word", heard) == 0.0


def test_a_sentence_matches_by_word_overlap():
    text = "Je vais à l'école tous les jours."
    assert tts.clip_score(text, "sentence", "Je vais à l'école tous les jours") == 1.0
    assert tts.passes("sentence", tts.clip_score(text, "sentence", "JE VAIS À L'ÉCOLE, TOUS LES JOURS!"))
    assert not tts.passes("sentence", tts.clip_score(text, "sentence", "Voy a la escuela todos los días"))


@pytest.mark.parametrize("value, on", [
    (None, True), ("", True), ("1", True), ("on", True),
    ("0", False), ("off", False), ("FALSE", False), (" no ", False),
])
def test_the_check_can_be_turned_off(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv(tts.CHECK_CLIPS_ENV, raising=False)
    else:
        monkeypatch.setenv(tts.CHECK_CLIPS_ENV, value)
    assert tts.clip_check_enabled() is on


# ---------------------------------------------------------------------------
# cached_clip with a check
# ---------------------------------------------------------------------------

def test_a_new_clip_is_checked_once(tmp_path, caplog):
    synth, check = Synth(), Check()
    with caplog.at_level(logging.WARNING, logger="german_pipeline.tts"):
        path = tts.cached_clip("l'école", "word", "fr", tmp_path, synth, check)
    assert path.read_bytes() == "ID3 1 l'école".encode()
    assert len(synth.calls) == 1 and [c[:3] for c in check.calls] == [("l'école", "word", "fr")]
    assert not caplog.records


def test_a_mismatch_gets_one_more_try(tmp_path, caplog):
    synth, check = Synth(), Check({1: "la escuela"})
    with caplog.at_level(logging.WARNING, logger="german_pipeline.tts"):
        path = tts.cached_clip("l'école", "word", "fr", tmp_path, synth, check)
    assert path.read_bytes() == "ID3 2 l'école".encode()        # the second clip matched
    assert len(synth.calls) == len(check.calls) == 2
    assert not caplog.records


def test_a_second_mismatch_keeps_a_clip_and_logs_it(tmp_path, caplog):
    text = "Je vais à l'école tous les jours."
    synth = Synth()
    check = Check({1: "Voy a la escuela todos los días", 2: "Je vais à la escuela tous les jours"})
    with caplog.at_level(logging.WARNING, logger="german_pipeline.tts"):
        path = tts.cached_clip(text, "sentence", "fr", tmp_path, synth, check)
    assert path.read_bytes() == f"ID3 2 {text}".encode()         # the closer of the two
    assert len(synth.calls) == len(check.calls) == 2              # no third try
    (rec,) = caplog.records
    msg = rec.getMessage()
    assert "did not match after a second try" in msg and "kept it" in msg
    assert text in msg and "Je vais à la escuela" in msg and tts.audio_name(text) in msg


def test_the_first_clip_is_kept_when_it_was_closer(tmp_path, caplog):
    text = "Je vais à l'école."
    synth, check = Synth(), Check({1: "Je vais à la escuela.", 2: "Yo voy a la escuela."})
    with caplog.at_level(logging.WARNING, logger="german_pipeline.tts"):
        path = tts.cached_clip(text, "sentence", "fr", tmp_path, synth, check)
    assert path.read_bytes() == f"ID3 1 {text}".encode()


def test_a_cached_clip_is_not_checked_again(tmp_path):
    synth, check = Synth(), Check()
    tts.cached_clip("das Haus", "word", "de", tmp_path, synth, check)
    tts.cached_clip("das Haus", "word", "de", tmp_path, synth, check)
    assert len(synth.calls) == len(check.calls) == 1


def test_a_check_that_cannot_run_keeps_the_clip(tmp_path, caplog):
    synth = Synth()
    with caplog.at_level(logging.WARNING, logger="german_pipeline.tts"):
        path = tts.cached_clip("das Haus", "word", "de", tmp_path, synth, Check(fail=True))
    assert path.read_bytes() == "ID3 1 das Haus".encode() and len(synth.calls) == 1
    assert "Could not check" in caplog.text


def test_a_failed_second_try_keeps_the_first_clip(tmp_path, caplog):
    synth, check = Synth(fail_after=1), Check({1: "la escuela"})
    with caplog.at_level(logging.WARNING, logger="german_pipeline.tts"):
        path = tts.cached_clip("l'école", "word", "fr", tmp_path, synth, check)
    assert path.read_bytes() == "ID3 1 l'école".encode()
    assert len(check.calls) == 1
    assert "Second try" in caplog.text and "did not match" in caplog.text


def test_without_a_check_nothing_is_transcribed(tmp_path):
    synth = Synth()
    path = tts.cached_clip("das Haus", "word", "de", tmp_path, synth)
    assert path.read_bytes() == "ID3 1 das Haus".encode() and len(synth.calls) == 1


# ---------------------------------------------------------------------------
# The OpenAI transcription (fake client)
# ---------------------------------------------------------------------------

def test_openai_check_transcribes_once_with_the_language_given(monkeypatch):
    seen = []

    class Transcriptions:
        def create(self, **kw):
            seen.append(kw)
            return SimpleNamespace(text=" L'école. ")

    client = SimpleNamespace(audio=SimpleNamespace(transcriptions=Transcriptions()))
    monkeypatch.setattr(llm, "get_client", lambda: client)
    assert tts.openai_check_clip("l'école", "word", "fr", b"ID3") == (1.0, "L'école.")
    (kw,) = seen
    assert kw["language"] == "fr" and kw["model"] == tts.CHECK_MODEL
    assert kw["file"].read() == b"ID3" and kw["file"].name.endswith(".mp3")


def test_openai_check_errors_become_llm_errors(monkeypatch):
    class Transcriptions:
        def create(self, **kw):
            raise RuntimeError("boom")

    monkeypatch.setattr(llm, "get_client",
                        lambda: SimpleNamespace(audio=SimpleNamespace(transcriptions=Transcriptions())))
    with pytest.raises(llm.LLMError):
        tts.openai_check_clip("l'école", "word", "fr", b"ID3")


# ---------------------------------------------------------------------------
# GET /audio
# ---------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "clips.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source, language) "
                "VALUES (10, 'école', 'l''école', 'school', 'noun, feminine', 'pipeline:fr', 'fr')")
    con.commit()
    con.close()
    monkeypatch.setenv(api.AUDIO_DIR_ENV, str(tmp_path / "clips"))
    synth, check = Synth(), Check({1: "la escuela"})
    monkeypatch.setattr(tts, "openai_synthesize", synth)
    monkeypatch.setattr(tts, "openai_check_clip", check)
    with TestClient(api.create_app(path)) as c:
        c.synth, c.check = synth, check
        yield c


def test_api_checks_new_clips_when_on(client, monkeypatch):
    monkeypatch.setenv(tts.CHECK_CLIPS_ENV, "1")
    first = client.get("/audio/10")
    again = client.get("/audio/10")
    assert first.status_code == again.status_code == 200
    assert first.content == again.content == "ID3 2 l'école".encode()
    assert len(client.synth.calls) == len(client.check.calls) == 2   # one retry, none for the cached clip


def test_api_skips_the_check_when_off(client):
    # conftest turns it off for every test; here that is the point.
    r = client.get("/audio/10")
    assert r.status_code == 200 and r.content == "ID3 1 l'école".encode()
    assert client.check.calls == [] and len(client.synth.calls) == 1


def test_api_serves_a_clip_when_the_check_fails(client, monkeypatch):
    monkeypatch.setenv(tts.CHECK_CLIPS_ENV, "on")
    monkeypatch.setattr(tts, "openai_check_clip", Check(fail=True))
    r = client.get("/audio/10")
    assert r.status_code == 200 and r.content == "ID3 1 l'école".encode()
