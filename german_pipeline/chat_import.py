"""
german_pipeline.chat_import
~~~~~~~~~~~~~~~~~~~~~~~~~~~
Turn a chat pasted from Teams (lessons with a German tutor) into clean,
learnable vocabulary items.

Pipeline::

    raw text ──preclean()──► ChatLine[]          drop timestamps, "Edited", speaker headers
             ──triage()────► TriageItem[]        LLM sorts each line into a kind and extracts
                                                 the German worth learning
             ──mark_duplicates()                 flag items already in vocab_items
             (user reviews / edits in the UI)
             ──build_rows()──► rows              merge with GPT enrichment, ready for
                                                 ingest_export.upsert_vocab_items()

Everything except the default LLM caller is pure and unit-tested.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from german_pipeline import languages

# ---------------------------------------------------------------------------
# Kinds
# ---------------------------------------------------------------------------

KINDS: tuple[str, ...] = (
    "word", "phrase", "sentence", "correction", "definition",
    "homework", "chat", "non_german", "noise",
)
LEARNABLE_KINDS = frozenset({"word", "phrase", "sentence", "correction", "definition"})

KIND_LABELS = {
    "word": "Word",
    "phrase": "Phrase",
    "sentence": "Sentence",
    "correction": "Correction",
    "definition": "Definition",
    "homework": "Homework / admin",
    "chat": "Chit-chat",
    "non_german": "Not German",
    "noise": "Noise",
}


@dataclass
class ChatLine:
    text: str
    speaker: Optional[str] = None  # "tutor" | "me" | None


@dataclass
class TriageItem:
    line: str
    speaker: Optional[str]
    kind: str
    learn: bool
    german: str
    note: str = ""
    in_db: bool = False
    db_match: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Step 1 — deterministic pre-clean
# ---------------------------------------------------------------------------

_TIME = r"(?:[01]?\d|2[0-3])[:.][0-5]\d(?:\s?[AaPp]\.?\s?[Mm]\.?)?"
_DATE = r"\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?"
_DAY = (
    r"(?:today|yesterday|heute|gestern|vorgestern|"
    r"mon|tue|wed|thu|fri|sat|sun|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)\.?"
)
# A date and/or time, optionally preceded by a day word ("Yesterday 7:54 AM", "Mo., 28.11. 09:10").
_TIMESTAMP_ONLY = re.compile(
    rf"^(?:{_DAY}[,\s]*)?(?:{_DATE}(?:[,\s]+{_TIME})?|{_TIME})$", re.IGNORECASE
)
# English date separators from the Teams UI. German words such as "heute" or "gestern"
# are NOT dropped on their own, since they may be vocabulary.
_EN_DAY_ONLY = re.compile(
    r"^(?:today|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday)$", re.IGNORECASE
)
_BRACKET_HEADER = re.compile(r"^\[(?P<ts>[^\]]*\d[^\]]*)\]\s*(?P<name>[^:]*?)\s*:?\s*(?P<rest>.*)$")
_TRAILING_TIME = re.compile(rf"\s+{_TIME}\s*$")
_UI_NOISE = {
    "edited", "bearbeitet", "like", "seen", "gesehen", "reply", "antworten",
    "has context menu", "heart", "laugh", "surprised", "sad", "angry",
}


def _initials(name: str) -> str:
    return "".join(p[0] for p in name.split() if p).upper()


def _speaker_for(name: str, me: str, tutor: str) -> Optional[str]:
    n = name.strip().casefold()
    if tutor and n == tutor.strip().casefold():
        return "tutor"
    if me and n == me.strip().casefold():
        return "me"
    return None


def preclean(raw: str, me: str = "", tutor: str = "") -> list[ChatLine]:
    """Split pasted chat text into message lines, dropping chat-UI clutter.

    Removes timestamps, date separators, "Edited" markers, avatar initials and
    speaker-name headers (used to attribute the following lines to ``"tutor"``
    or ``"me"``). Exact duplicate lines (case-insensitive) are kept once.
    """
    names = [n for n in (me, tutor) if n and n.strip()]
    initials = {_initials(n) for n in names}
    lines: list[ChatLine] = []
    seen: set[str] = set()
    speaker: Optional[str] = None

    for raw_line in raw.splitlines():
        s = raw_line.strip().strip("​﻿").strip()
        if not s:
            continue

        m = _BRACKET_HEADER.match(s)
        if m:
            who = _speaker_for(m.group("name"), me, tutor)
            if who or m.group("name"):
                speaker = who
            s = m.group("rest").strip()
            if not s:
                continue

        s = _TRAILING_TIME.sub("", s).strip()
        if not s:
            continue
        low = s.casefold()
        if low in _UI_NOISE or _TIMESTAMP_ONLY.match(s) or _EN_DAY_ONLY.match(s) or s in initials:
            continue

        # "Name" or "Name 7:54 AM" / "Name, Yesterday 7:54" header lines.
        header = None
        for n in names:
            if low == n.casefold() or re.match(
                rf"^{re.escape(n)}[\s,]+(?:{_DAY}[,\s]*)?(?:{_DATE}[,\s]*)?{_TIME}$", s, re.IGNORECASE
            ):
                header = n
                break
        if header:
            speaker = _speaker_for(header, me, tutor)
            continue

        key = low
        if key in seen:
            continue
        seen.add(key)
        lines.append(ChatLine(s, speaker))
    return lines


# ---------------------------------------------------------------------------
# Step 2 — LLM triage
# ---------------------------------------------------------------------------

TRIAGE_SYSTEM_PROMPT = """
You sort lines from a chat between a German learner and their German tutor.
The learner's other languages are English and Afrikaans. Each input line is one
chat message (or part of one), prefixed with its id and, when known, the speaker
in brackets: [tutor], [me] or [?].

Return a JSON object {"items": [...]} with exactly one object per input id:
  {"id": <int>, "kind": <kind>, "learn": <bool>, "german": <string>, "note": <string>}

kind is one of:
- "word": a single German word or compound (nouns may carry an article), or a German abbreviation.
- "phrase": a German expression, collocation or idiom that is not a full sentence
  (e.g. "weniger besitzen", "ins kalte Wasser springen", "provisorisch hergerichtet").
- "sentence": a full German sentence worth keeping as a model sentence.
- "correction": the line corrects a mistake (e.g. "nicht X, sondern Y", "*habe", "X -> Y" where X was wrong).
- "definition": the line explains or glosses a German term (e.g. "In Schuss sein = in gutem Zustand sein",
  "besitzen --> haben" when it maps a harder word to a simpler synonym).
- "homework": tasks, exercises, page numbers, deadlines, materials, lesson logistics about learning content.
- "chat": greetings, scheduling, small talk or replies in any language (e.g. "Hallo, kann ich dich anrufen?", "ja", "danke").
- "non_german": English or Afrikaans text with nothing German to learn.
- "noise": leftover interface text, names, timestamps, links, emoji.

Rules for "german" (this becomes the flashcard):
- Keep the form the tutor gave: nouns with their article if one was given, verbs as infinitives,
  reflexive verbs with "sich", phrases as written.
- Fix obvious typos and capitalisation (e.g. "Die lIste abhaken" -> "die Liste abhaken";
  capitalise nouns; lower-case articles at the start of a phrase). Never translate or change the meaning.
- correction: put the correct form in "german" and "instead of: <wrong form>" in "note".
- definition: put the German term being explained in "german" and the explanation (e.g. "≈ haben") in "note".
- Mixed-language lines: put only the German part in "german"; put a short helpful remainder in "note".
- For homework, chat, non_german and noise use "german": "".

"learn" is true for word, phrase, sentence, correction and definition unless the item is trivial
(a lone "ja"/"ok", a person's name); otherwise false.
"note" is short English, only when it adds something (translations are added later, so do not translate).
Tutor messages usually contain vocabulary; the learner's own messages are often questions, attempts or notes.
Output JSON only.
""".strip()

CompleteFn = Callable[[str, str], str]


def openai_complete(system: str, user: str) -> str:
    """Default LLM caller: JSON mode on the configured model (OPENAI_MODEL).

    Raises ``llm.LLMError`` with a readable message on key / model / network problems.
    """
    from german_pipeline import llm

    return llm.complete(system, user, json_mode=True, reasoning_effort="low") or "{}"


def format_triage_input(lines: list[ChatLine], offset: int = 0) -> str:
    tag = {"tutor": "[tutor]", "me": "[me]"}
    return "\n".join(f"{offset + i} {tag.get(l.speaker, '[?]')} {l.text}" for i, l in enumerate(lines))


def parse_triage_response(raw: str, lines: list[ChatLine], offset: int = 0) -> list[TriageItem]:
    """Turn the model's JSON into one TriageItem per input line, defensively.

    Lines the model skipped or garbled are kept as unclassified phrases with
    ``learn=False`` so the user still sees them in the review step.
    """
    from german_pipeline.llm import parse_json  # tolerates ```json fences / stray prose

    try:
        data = parse_json(raw)
        entries = data.get("items", []) if isinstance(data, dict) else data
    except (json.JSONDecodeError, ValueError, AttributeError, TypeError):
        entries = []
    by_id: dict[int, dict] = {}
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        try:
            by_id[int(e.get("id"))] = e
        except (TypeError, ValueError):
            continue

    items: list[TriageItem] = []
    for i, line in enumerate(lines):
        e = by_id.get(offset + i)
        if e is None:
            items.append(TriageItem(line.text, line.speaker, "phrase", False, line.text, "not classified, check manually"))
            continue
        kind = str(e.get("kind", "")).strip().lower()
        if kind not in KINDS:
            kind = "phrase"
        german = str(e.get("german") or "").strip()
        note = str(e.get("note") or "").strip()
        learn = bool(e.get("learn")) and kind in LEARNABLE_KINDS
        if learn and not german:
            german = line.text
        items.append(TriageItem(line.text, line.speaker, kind, learn, german, note))
    return items


def triage(
    lines: list[ChatLine],
    complete: Optional[CompleteFn] = None,
    batch_size: int = 60,
) -> list[TriageItem]:
    """Classify every line with the LLM (in batches) and extract learnable German."""
    complete = complete or openai_complete
    items: list[TriageItem] = []
    for start in range(0, len(lines), batch_size):
        batch = lines[start:start + batch_size]
        raw = complete(TRIAGE_SYSTEM_PROMPT, format_triage_input(batch, offset=start))
        items.extend(parse_triage_response(raw, batch, offset=start))
    return items


# ---------------------------------------------------------------------------
# Step 3 — duplicates against the DB
# ---------------------------------------------------------------------------

def term_key(s: str, language: str = "de") -> str:
    """Normalise a term for duplicate detection: the language's articles and
    reflexive pronoun ('sich'; profile ``term_prefix_re``), case, punctuation."""
    s = s.casefold().strip()
    s = re.sub(r"[\"'“”„‚‘’!?.,;:()\[\]]", " ", s)
    s = re.sub("^" + languages.get(language).term_prefix_re, "", s.strip())
    return re.sub(r"\s+", " ", s).strip()


def load_existing_terms(con: sqlite3.Connection, language: str = "de") -> dict[str, str]:
    """Map term_key → stored word for every vocab item in *language*."""
    out: dict[str, str] = {}
    has_language = "language" in {r[1] for r in con.execute("PRAGMA table_info(vocab_items)")}
    for de, de_art in con.execute(
            "SELECT de, de_mit_artikel FROM vocab_items"
            + (" WHERE language = ?" if has_language else ""),
            (language,) if has_language else ()).fetchall():
        for s in (de, de_art):
            if s:
                out.setdefault(term_key(s, language), de_art or de)
    return out


def mark_duplicates(items: list[TriageItem], existing: dict[str, str]) -> list[TriageItem]:
    """Flag items whose German is already in the DB and switch them off by default."""
    for it in items:
        match = existing.get(term_key(it.german)) if it.german else None
        it.in_db = bool(match)
        it.db_match = match or ""
        if it.in_db:
            it.learn = False
    return items


def summarize(items: Iterable[TriageItem]) -> Counter:
    return Counter(it.kind for it in items)


# ---------------------------------------------------------------------------
# Step 4 — merge with enrichment into DB rows
# ---------------------------------------------------------------------------

def build_rows(approved: list[TriageItem], enriched: list[dict]) -> list[dict]:
    """Combine approved items with GPT enrichment into rows for ``upsert_vocab_items``.

    ``enriched`` is the output of ``vocab_export_core.get_vocabulary_data`` for
    ``[it.german for it in approved]``. Matched by position when the lengths
    agree, otherwise by normalised German. The triage note is appended to the
    notes so context such as "instead of: …" survives.
    """
    by_key = {term_key(str(e.get("deutsch", ""))): e for e in enriched}
    rows: list[dict] = []
    for i, it in enumerate(approved):
        e = enriched[i] if len(enriched) == len(approved) else by_key.get(term_key(it.german), {})
        notes = str(e.get("hinweise") or "").strip()
        extra = []
        if it.kind in ("correction", "definition") and it.note:
            extra.append(it.note)
        elif it.note:
            extra.append(f"Tutor chat: {it.note}")
        if extra:
            notes = f"{notes} · {' · '.join(extra)}" if notes else " · ".join(extra)
        rows.append({
            "de": str(e.get("deutsch") or it.german).strip(),
            "de_mit_artikel": str(e.get("deutsch_mit_artikel") or e.get("deutsch") or it.german).strip(),
            "en": str(e.get("englisch") or "").strip(),
            "af": str(e.get("afrikaans") or "").strip(),
            "notes": notes,
        })
    return rows
