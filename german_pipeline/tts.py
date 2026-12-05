"""
German text-to-speech: pre-generated audio files for the word trees.

Browsers only pronounce German correctly when a German voice is installed, so
the word-tree app plays pre-generated MP3s first. This module creates them.

Files are content-addressed: ``<sha1(text)[:12]>.mp3``. Re-running only
synthesises text that has no file yet, so new or edited trees get audio and
unchanged ones cost nothing. ``manifest.js`` maps each text to its file and is
loaded by the app as a plain ``<script>`` (works from ``file://`` too).

Settings (``.env``):

    OPENAI_TTS_MODEL   default gpt-4o-mini-tts
    OPENAI_TTS_VOICE   default marin (the language profile's voice)

Other languages (issue #105)
----------------------------
Synthesis takes a ``language``: the voice and the instructions come from its
profile (``german_pipeline/languages/``), so French is read by a French
speaker with French instructions.  :func:`cached_clip` makes clips on demand
for the practice app (``GET /audio/{vocab_id}`` in ``api.py``): content-
addressed files in ``<cache>/<language>/``, synthesised once per text.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from german_pipeline import languages, llm, word_trees

DEFAULT_TTS_MODEL = "gpt-4o-mini-tts"
DEFAULT_TTS_VOICE = languages.get("de").tts_voice

ROOT = Path(__file__).resolve().parents[1]
WORD_TREES_DIR = ROOT / "word_trees"
AUDIO_DIR = WORD_TREES_DIR / "audio"
MANIFEST_NAME = "manifest.js"

# Instructions in German (from the German language profile, issue #101): a
# lone word such as "bekommen" otherwise often comes out as English.
INSTRUCTIONS = languages.get("de").tts_instructions

# Verification: a clip passes when speech recognition hears the right German.
WORD_PASS = 1.0
SENTENCE_PASS = 0.9

# Extra guidance for texts a listener found mispronounced. Speech recognition
# can't catch these (it still hears the right word), so they come from ears.
# Re-record after adding one: `python cli.py word-tree-audio --redo <text>`.
PRONUNCIATION_HINTS = {
    "erziehen": (
        "Aussprache: [ɛɐ̯ˈtsiːən]. Die Vorsilbe „er“ ist kurz und unbetont und geht direkt in „ziehen“ "
        "über, ohne zusätzlichen Vokal dazwischen: nicht „ere-ziehen“. Betonung auf „zie“."
    ),
}


def instructions_for(text: str, kind: str, language: str = "de") -> str:
    """TTS instructions for *text* ("word" or "sentence") in *language*, in
    that language.  Pronunciation hints are German only."""
    if language != "de":
        return languages.get(language).tts_instructions[kind]
    hint = PRONUNCIATION_HINTS.get(text)
    return INSTRUCTIONS[kind] + (" " + hint if hint else "")


def tts_model() -> str:
    return os.getenv("OPENAI_TTS_MODEL", "").strip() or DEFAULT_TTS_MODEL


def tts_voice(language: str = "de") -> str:
    return os.getenv("OPENAI_TTS_VOICE", "").strip() or languages.get(language).tts_voice


def audio_name(text: str) -> str:
    """File name for *text*. The app never computes it; it looks it up in the manifest."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12] + ".mp3"


# ---------------------------------------------------------------------------
# Texts the app can speak
# ---------------------------------------------------------------------------

def load_trees(data_js: Path = WORD_TREES_DIR / "data.js") -> list[dict]:
    """Read ``window.WORD_TREES`` from data.js (via node, so the JS is parsed exactly)."""
    return word_trees.load_data(data_js)["trees"]


def speakable_texts(trees: list[dict]) -> dict[str, str]:
    """Every string the app passes to speak(), mapped to its kind ("word" | "sentence").

    Mirrors app.js: the root verb, ``sayWord(b)`` (``sich `` + word for reflexives)
    and the example sentence with its ``{braces}`` removed.
    """
    texts: dict[str, str] = {}
    for t in trees:
        texts.setdefault(t["verb"], "word")
        for b in t["branches"]:
            texts.setdefault(("sich " if b.get("refl") else "") + b["word"], "word")
            ex = (b.get("ex") or {}).get("de")
            if ex:
                texts.setdefault(ex.replace("{", "").replace("}", ""), "sentence")
    return texts


# ---------------------------------------------------------------------------
# Synthesis
# ---------------------------------------------------------------------------

SynthFn = Callable[[str, str], bytes]


def openai_synthesize(text: str, kind: str, language: str = "de") -> bytes:
    """MP3 bytes for *text* (in *language*) from the configured OpenAI TTS model."""
    model = tts_model()
    try:
        resp = llm.get_client().audio.speech.create(
            model=model,
            voice=tts_voice(language),
            input=text,
            instructions=instructions_for(text, kind, language),
            response_format="mp3",
        )
        return resp.content
    except llm.LLMError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped to a readable message
        err = llm.friendly_error(exc, model)
        if err.kind == "model":
            err = llm.LLMError(
                f"The TTS model '{model}' isn't available (retired, misspelled, or no access). "
                f"Set OPENAI_TTS_MODEL in .env.", "model", err.detail)
        raise err from exc


def _words(s: str) -> list[str]:
    s = s.lower().replace("ß", "ss")
    return re.sub(r"[^a-zäöü0-9 ]", " ", s).split()


def score_transcript(text: str, kind: str, heard: list[str], language: str) -> float:
    """0..1: how well the transcripts match *text*; halved unless heard as German.

    *heard* are transcripts with German forced (several models, since each
    mishears differently); *language* is what auto-detection thought it was.
    """
    target = _words(text)
    if kind == "word":
        match = 1.0 if any(_words(h) == target for h in heard) else 0.0
    else:
        match = max((difflib.SequenceMatcher(None, target, _words(h)).ratio() for h in heard), default=0.0)
    return match if language == "german" else match * 0.5


def passes(kind: str, score: float) -> bool:
    return score >= (WORD_PASS if kind == "word" else SENTENCE_PASS)


VerifyFn = Callable[[str, str, bytes], tuple[float, str]]


def openai_verify(text: str, kind: str, audio: bytes) -> tuple[float, str]:
    """Transcribe *audio* back and score it. Returns (score, what was heard)."""
    client = llm.get_client()

    def transcribe(model: str, **kw):
        f = io.BytesIO(audio)
        f.name = "clip.mp3"
        return client.audio.transcriptions.create(model=model, file=f, **kw)

    try:
        heard = [transcribe(m, language="de").text.strip() for m in ("gpt-4o-transcribe", "whisper-1")]
        language = transcribe("whisper-1", response_format="verbose_json").language
    except Exception as exc:  # noqa: BLE001
        raise llm.friendly_error(exc, "whisper-1") from exc
    return score_transcript(text, kind, heard, language), f"{' | '.join(heard)} [{language}]"


@dataclass
class AudioReport:
    total: int
    created: list[str]
    skipped: int
    removed: list[str]
    failed: dict[str, str]
    unverified: dict[str, str] = field(default_factory=dict)  # text -> what recognition heard
    retried: int = 0


def write_manifest(entries: dict[str, str], audio_dir: Path, model: str, voice: str) -> Path:
    body = json.dumps(dict(sorted(entries.items())), ensure_ascii=False, indent=1)
    path = audio_dir / MANIFEST_NAME
    path.write_text(
        "// Generated by `python cli.py word-tree-audio`. Do not edit.\n"
        f"// model: {model}, voice: {voice}\n"
        f"window.WT_AUDIO = {body};\n",
        encoding="utf-8",
    )
    return path


def generate(
    texts: dict[str, str],
    audio_dir: Path = AUDIO_DIR,
    synthesize: Optional[SynthFn] = None,
    verify: Optional[VerifyFn] = None,
    tries: int = 1,
    force: bool = False,
    recheck: bool = False,
    redo: Iterable[str] = (),
    prune: bool = False,
    dry_run: bool = False,
    workers: int = 4,
    on_progress: Optional[Callable[[str], None]] = None,
) -> AudioReport:
    """Create missing audio files for *texts* and rewrite the manifest.

    Only texts without a file are synthesised (all of them with ``force``,
    plus the texts in *redo*, e.g. ones a listener found mispronounced).
    With *verify*, each new clip is transcribed back and regenerated up to
    *tries* times until it passes; the best attempt is kept, and clips that
    never pass are reported in ``unverified`` for a human to listen to.
    ``recheck`` verifies existing files too and regenerates those that fail.
    ``prune`` deletes MP3s no current text refers to. Failed texts are left
    out of the manifest, so the app falls back to the browser voice for them.
    """
    synthesize = synthesize or openai_synthesize
    audio_dir.mkdir(parents=True, exist_ok=True)
    wanted = {text: audio_name(text) for text in texts}
    exists = {t for t, name in wanted.items() if (audio_dir / name).exists()}
    redo = set(redo)
    unknown = redo - set(texts)
    if unknown:
        raise ValueError(f"Not in the word trees: {', '.join(sorted(unknown))}")
    todo = [t for t in wanted if force or recheck or t not in exists or t in redo]

    created: list[str] = []
    failed: dict[str, str] = {}
    unverified: dict[str, str] = {}
    retried = 0
    kept = 0
    if not dry_run and todo:
        def work(text: str) -> tuple[str, str, Optional[str], int]:
            """Returns (text, status, detail, extra attempts); status: kept|created|unverified|failed."""
            kind, path = texts[text], audio_dir / wanted[text]
            try:
                best: tuple[float, bytes, str] | None = None
                if recheck and not force and text not in redo and text in exists and verify:
                    data = path.read_bytes()
                    score, heard = verify(text, kind, data)
                    if passes(kind, score):
                        return text, "kept", None, 0
                    best = (score, data, heard)
                attempts = 0
                for _ in range(max(1, tries) if verify else 1):
                    attempts += 1
                    data = synthesize(text, kind)
                    if not data:
                        continue
                    if not verify:
                        best = (1.0, data, "")
                        break
                    score, heard = verify(text, kind, data)
                    if best is None or score > best[0]:
                        best = (score, data, heard)
                    if passes(kind, score):
                        break
                if best is None:
                    return text, "failed", "empty audio", attempts - 1
                path.write_bytes(best[1])
                if verify and not passes(kind, best[0]):
                    return text, "unverified", best[2], attempts - 1
                return text, "created", None, attempts - 1
            except llm.LLMError as e:
                if e.kind in ("auth", "config", "quota", "model"):
                    raise  # same for every text: stop instead of failing 260 times
                return text, "failed", str(e), 0

        mark = {"kept": "· ", "created": "✓ ", "unverified": "? ", "failed": "✗ "}
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for text, status, detail, extra in pool.map(work, todo):
                retried += extra
                if status == "failed":
                    failed[text] = detail or ""
                elif status == "kept":
                    kept += 1
                else:
                    created.append(text)
                    if status == "unverified":
                        unverified[text] = detail or ""
                if on_progress:
                    on_progress(mark[status] + text + (f"   (heard: {detail})" if status == "unverified" else "")
                                + (f"   (attempts: {extra + 1})" if extra else ""))

    removed: list[str] = []
    if prune and not dry_run:
        keep = set(wanted.values())
        for f in audio_dir.glob("*.mp3"):
            if f.name not in keep:
                f.unlink()
                removed.append(f.name)

    if not dry_run:
        present = {t: n for t, n in wanted.items() if (audio_dir / n).exists()}
        write_manifest(present, audio_dir, tts_model(), tts_voice())

    return AudioReport(total=len(texts), created=created if not dry_run else todo,
                       skipped=len(texts) - len(todo) + kept, removed=removed, failed=failed,
                       unverified=unverified, retried=retried)


# ---------------------------------------------------------------------------
# On-demand clips for the practice app (#105)
# ---------------------------------------------------------------------------

KINDS: tuple[str, ...] = ("word", "sentence")
#: Longest text :func:`cached_clip` reads (a word, a phrase or an example sentence).
MAX_CLIP_CHARS = 300


def cached_clip(text: str, kind: str, language: str, cache_dir: Path,
                synthesize: Optional[Callable[[str, str, str], bytes]] = None) -> Path:
    """The MP3 of *text* in *language*, made on first use and kept in
    ``cache_dir/<language>/<audio_name(text)>``.  Raises ``ValueError`` for
    an unknown kind or language or an empty or overlong text, and
    ``llm.LLMError`` when synthesis fails (nothing is written then)."""
    text = " ".join(text.split())
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if language not in languages.codes():
        raise ValueError(f"unknown language {language!r}")
    if not text or len(text) > MAX_CLIP_CHARS:
        raise ValueError("nothing to read" if not text else "text too long to read")
    folder = Path(cache_dir) / language
    path = folder / audio_name(text)
    if path.exists() and path.stat().st_size:
        return path
    data = (synthesize or openai_synthesize)(text, kind, language)
    if not data:
        raise llm.LLMError("The speech model returned no audio.", "unknown")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)                            # never a half-written clip
    return path
