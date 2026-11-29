"""
Tests for german_pipeline.tts — which texts get audio, incremental generation,
pruning and the manifest. No network: synthesis is injected.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import llm, tts  # noqa: E402

TREES = [{
    "verb": "ziehen",
    "branches": [
        {"word": "anziehen", "refl": True, "ex": {"de": "Ich {ziehe} mich {an}."}},
        {"word": "umziehen", "ex": {"de": "Wir {ziehen} nächste Woche {um}."}},
        {"word": "ziehen", "ex": {}},  # same text as the root verb: listed once
    ],
}]


def _manifest(audio_dir: Path) -> dict:
    src = (audio_dir / tts.MANIFEST_NAME).read_text(encoding="utf-8")
    return json.loads(src.split("window.WT_AUDIO = ", 1)[1].rstrip().rstrip(";"))


class Synth:
    def __init__(self, fail=()):
        self.calls: list[tuple[str, str]] = []
        self.fail = set(fail)

    def __call__(self, text, kind):
        self.calls.append((text, kind))
        if text in self.fail:
            raise llm.LLMError("boom", "unknown")
        return b"ID3" + text.encode()


def test_speakable_texts_match_what_the_app_speaks():
    texts = tts.speakable_texts(TREES)
    assert texts == {
        "ziehen": "word",
        "sich anziehen": "word",                     # sayWord(): reflexive prefix
        "Ich ziehe mich an.": "sentence",            # plain(): braces removed
        "umziehen": "word",
        "Wir ziehen nächste Woche um.": "sentence",
    }


def test_audio_name_is_stable_and_content_addressed():
    assert tts.audio_name("aufstehen") == tts.audio_name("aufstehen")
    assert tts.audio_name("aufstehen") != tts.audio_name("aufstehen.")
    assert tts.audio_name("ü").endswith(".mp3") and len(tts.audio_name("ü")) == 16


def test_generate_only_creates_missing_files(tmp_path):
    texts = tts.speakable_texts(TREES)
    first = Synth()
    rep = tts.generate(texts, audio_dir=tmp_path, synthesize=first)
    assert len(first.calls) == len(texts) and rep.skipped == 0
    assert _manifest(tmp_path) == {t: tts.audio_name(t) for t in texts}

    # Edit one sentence: only that one is synthesised again
    texts2 = dict(texts)
    del texts2["Wir ziehen nächste Woche um."]
    texts2["Wir ziehen im Mai um."] = "sentence"
    second = Synth()
    rep2 = tts.generate(texts2, audio_dir=tmp_path, synthesize=second)
    assert second.calls == [("Wir ziehen im Mai um.", "sentence")]
    assert rep2.skipped == len(texts2) - 1
    assert "Wir ziehen nächste Woche um." not in _manifest(tmp_path)
    # Old file stays until pruned
    assert (tmp_path / tts.audio_name("Wir ziehen nächste Woche um.")).exists()

    rep3 = tts.generate(texts2, audio_dir=tmp_path, synthesize=Synth(), prune=True)
    assert rep3.removed == [tts.audio_name("Wir ziehen nächste Woche um.")]


def test_force_regenerates_everything(tmp_path):
    texts = tts.speakable_texts(TREES)
    tts.generate(texts, audio_dir=tmp_path, synthesize=Synth())
    again = Synth()
    tts.generate(texts, audio_dir=tmp_path, synthesize=again, force=True)
    assert len(again.calls) == len(texts)


def test_dry_run_writes_nothing(tmp_path):
    synth = Synth()
    rep = tts.generate(tts.speakable_texts(TREES), audio_dir=tmp_path, synthesize=synth, dry_run=True)
    assert synth.calls == [] and len(rep.created) == 5
    assert not list(tmp_path.iterdir())


def test_failed_text_is_left_out_of_manifest(tmp_path):
    texts = tts.speakable_texts(TREES)
    rep = tts.generate(texts, audio_dir=tmp_path, synthesize=Synth(fail={"umziehen"}))
    assert set(rep.failed) == {"umziehen"}
    assert "umziehen" not in _manifest(tmp_path) and len(_manifest(tmp_path)) == len(texts) - 1


def test_account_level_errors_stop_the_run(tmp_path):
    def no_credit(text, kind):
        raise llm.LLMError("no credit", "quota")
    with pytest.raises(llm.LLMError) as ei:
        tts.generate(tts.speakable_texts(TREES), audio_dir=tmp_path, synthesize=no_credit, workers=1)
    assert ei.value.kind == "quota"


# ── verification ──────────────────────────────────────────────────────────────

def test_score_transcript():
    s = tts.score_transcript
    assert s("bekommen", "word", ["Be common", "bekommen."], "german") == 1.0     # any model may match
    assert s("bekommen", "word", ["Be common", "be common"], "german") == 0.0
    assert s("bekommen", "word", ["bekommen"], "english") == 0.5                   # sounded English
    assert s("Fuß", "word", ["Fuss"], "german") == 1.0                              # ß ~ ss
    sent = "Ich ziehe mich an."
    assert s(sent, "sentence", ["Ich ziehe mich an"], "german") == 1.0
    assert tts.passes("sentence", s(sent, "sentence", ["Ich ziehe dich an"], "german")) is False
    assert tts.passes("word", 0.99) is False and tts.passes("sentence", 0.9) is True


class Verify:
    """Passes a text on its Nth attempt (attempts counted per text)."""
    def __init__(self, pass_on: dict[str, int]):
        self.pass_on = pass_on
        self.seen: dict[str, int] = {}

    def __call__(self, text, kind, audio):
        n = self.seen[text] = self.seen.get(text, 0) + 1
        need = self.pass_on.get(text, 1)
        return (1.0 if n >= need else 0.1 * n), f"heard#{n}"


def test_verify_retries_until_pass_and_reports_never_passing(tmp_path):
    texts = {"bekommen": "word", "kommen": "word", "begehen": "word"}
    synth = Synth()
    rep = tts.generate(texts, audio_dir=tmp_path, synthesize=synth, workers=1,
                       verify=Verify({"bekommen": 3, "begehen": 99}), tries=4)
    calls = [t for t, _ in synth.calls]
    assert calls.count("kommen") == 1 and calls.count("bekommen") == 3 and calls.count("begehen") == 4
    assert rep.retried == 2 + 3
    assert rep.unverified == {"begehen": "heard#4"}              # best attempt kept and reported
    assert "begehen" in _manifest(tmp_path)                       # still playable
    assert len(rep.created) == 3


def test_recheck_keeps_passing_files_and_redoes_failing_ones(tmp_path):
    texts = {"kommen": "word", "bekommen": "word"}
    tts.generate(texts, audio_dir=tmp_path, synthesize=Synth())
    synth = Synth()
    rep = tts.generate(texts, audio_dir=tmp_path, synthesize=synth, workers=1, recheck=True, tries=2,
                       verify=Verify({"bekommen": 2}))
    assert [t for t, _ in synth.calls] == ["bekommen"]           # existing kommen passed: not regenerated
    assert rep.skipped == 1 and rep.created == ["bekommen"] and not rep.unverified


def test_redo_rerecords_only_named_texts(tmp_path):
    texts = tts.speakable_texts(TREES)
    tts.generate(texts, audio_dir=tmp_path, synthesize=Synth())
    synth = Synth()
    rep = tts.generate(texts, audio_dir=tmp_path, synthesize=synth, redo=["umziehen"])
    assert synth.calls == [("umziehen", "word")] and rep.created == ["umziehen"]
    with pytest.raises(ValueError):
        tts.generate(texts, audio_dir=tmp_path, synthesize=synth, redo=["gibtsnicht"])


def test_pronunciation_hint_is_added_only_for_its_text(monkeypatch):
    monkeypatch.setitem(tts.PRONUNCIATION_HINTS, "erziehen", "HINT")
    assert tts.instructions_for("erziehen", "word") == tts.INSTRUCTIONS["word"] + " HINT"
    assert tts.instructions_for("ziehen", "word") == tts.INSTRUCTIONS["word"]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_load_trees_reads_real_data_js():
    trees = tts.load_trees()
    texts = tts.speakable_texts(trees)
    assert len(trees) >= 18 and "stehen" in texts and "aufstehen" in texts
    assert not any("{" in t or "}" in t for t in texts)


def test_committed_manifest_covers_every_text():
    """If this fails, run `python cli.py word-tree-audio` after editing data.js."""
    if not shutil.which("node") or not (tts.AUDIO_DIR / tts.MANIFEST_NAME).exists():
        pytest.skip("node or manifest missing")
    manifest = _manifest(tts.AUDIO_DIR)
    missing = [t for t in tts.speakable_texts(tts.load_trees()) if t not in manifest]
    assert not missing, f"{len(missing)} texts have no audio, e.g. {missing[:3]}"
    assert all((tts.AUDIO_DIR / f).exists() for f in manifest.values())
