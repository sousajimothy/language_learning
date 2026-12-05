"""Listen buttons for German in the phone app (issue #132). Temporary DBs and fake speech only."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import api, storage, tts

JS = (ROOT / "phone_app" / "app.js").read_text(encoding="utf-8")


def _listen_source() -> str:
    start = JS.index("function listenButton(it, kind)")
    return JS[start:JS.index("\n  }\n", start)]


def test_listen_button_is_no_longer_french_only():
    src = _listen_source()
    assert "langCode()" not in src
    assert "if (!it.vocab_id || NO_AUDIO.has(it.drill_type)) return null;" in src
    no_audio = re.search(r"const NO_AUDIO = new Set\(\[([^\]]*)\]\)", JS).group(1)
    assert {s.strip(" '") for s in no_audio.split(",")} == {"grammar_form", "grammar_choice", "contrast"}


def test_clip_is_only_fetched_when_the_button_is_tapped():
    src = _listen_source()
    assert src.index("addEventListener('click'") < src.index("new Audio(")
    assert JS.count("new Audio(") == 1 and "/audio/" not in JS.replace(src, "").split("*/", 1)[1]


class Synth:
    def __init__(self):
        self.calls = []

    def __call__(self, text, kind, language):
        self.calls.append((text, kind, language))
        return b"ID3" + text.encode()


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "de.db"
    con = storage.connect(path)
    storage.init_db(con)
    con.execute("INSERT INTO vocab_items (id, de, de_mit_artikel, en, notes, source) "
                "VALUES (1, 'Haus', 'das Haus', 'house', 'Substantiv', 'pipeline:t')")
    storage.insert_example(con, vocab_id=1, de_sentence="Das Haus ist groß.",
                           en_sentence="The house is big.", cloze="Haus")
    con.commit()
    con.close()
    monkeypatch.setenv(api.AUDIO_DIR_ENV, str(tmp_path / "clips"))
    synth = Synth()
    monkeypatch.setattr(tts, "openai_synthesize", synth)
    with TestClient(api.create_app(path)) as c:
        c.synth, c.clips = synth, tmp_path / "clips"
        yield c


def test_german_word_and_sentence_are_read_once_then_served_from_disk(client):
    word = client.get("/audio/1")
    sentence = client.get("/audio/1", params={"kind": "sentence"})
    again = client.get("/audio/1")
    assert word.status_code == sentence.status_code == again.status_code == 200
    assert word.content == again.content == "ID3das Haus".encode()
    assert sentence.content == "ID3Das Haus ist groß.".encode()
    assert client.synth.calls == [("das Haus", "word", "de"), ("Das Haus ist groß.", "sentence", "de")]
    assert {p.parent.name for p in client.clips.rglob("*.mp3")} == {"de"}


def test_german_clips_use_the_german_instructions():
    assert tts.instructions_for("das Haus", "word", "de").startswith(tts.INSTRUCTIONS["word"])
    assert tts.instructions_for("Das Haus ist groß.", "sentence", "de") == tts.INSTRUCTIONS["sentence"]


def test_german_feedback_is_otherwise_unchanged():
    # Same verdict wording and layout; only the 🔊 buttons are new for German.
    assert "h('p', { class: 'expected', lang: langCode() }, res.expected, listenButton(it, 'word'))" in JS
    assert "h('p', { class: 'de', lang: langCode() }, res.example.de, listenButton(it, 'sentence'))" in JS
    assert "ui('app_correct', 'Correct!')" in JS
