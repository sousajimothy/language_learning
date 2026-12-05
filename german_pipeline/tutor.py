"""
german_pipeline.tutor
~~~~~~~~~~~~~~~~~~~~~
AI tutor conversations from weak and due words (issue #45).

A short text chat on the phone.  The tutor steers the conversation so the
learner has to use a handful of their own words (due for review today, or
weak), answers in simple German and points out a more natural way to say
things as it goes.  At the end the learner ticks the corrections worth
keeping and saves them as contrast cards (:mod:`german_pipeline.contrast`),
which come back in practice like any other item.

Flow (all through ``german_pipeline.api``):

1. :func:`pick_targets` — 3–6 words: due items from today's plan
   (``daily.today_plan``, most at risk first) and weak items (lowest recent
   accuracy, ``storage.query_worst_items``), then other words still being
   learned.  Only words and short phrases; grammar exercises and contrast
   cards are left out.  Reads only.
2. :func:`opening` / :func:`take_turn` — **one LLM call per turn**
   (``llm.create``, JSON mode, capped tokens): the tutor's reply, its English
   translation and the corrections of the learner's last message.  The
   learner's message is checked for the target words without the LLM
   (:func:`used_ids`, the Reader's matching of inflected and split forms).
   A conversation has at most :data:`MAX_TURNS` learner messages.
3. :func:`summarize` — the end: which words were used, the corrections
   without duplicates, each marked when it is already saved.  No LLM call.
4. :func:`save` — the ticked corrections become contrast cards (source
   ``pipeline:tutor``), through the Chat Import path (``chat_import.build_rows``
   → ``ingest_export.upsert_vocab_items``) with the corrected sentence as the
   example.  Duplicates are reported, not re-added.  They have no review
   state yet: they come up as new items in the daily plan, or straight away
   with "Practise them now" on the phone.

Conversations are not stored on the server: the phone keeps the chat
(``localStorage``) and sends the history with each turn, like the Reader
keeps its text.  The server stays stateless, needs no new table (schema 5
unchanged) and keeps no chat text; only the corrections the learner chooses
to save reach the DB.

Tone (issue #59, non-punitive): the tutor encourages and explains; a
correction is "a more natural way to say it", recast in the reply, never
"wrong" or "a mistake", and nothing is counted.
"""

from __future__ import annotations

import json
import logging
import random
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterable, Optional, Sequence

from german_pipeline import chat_import, contrast, reader, srs

log = logging.getLogger(__name__)

#: ``vocab_items.source`` of saved corrections.
SOURCE = "pipeline:tutor"
#: ``examples.style_tag`` of a correction's corrected sentence.
EXAMPLE_STYLE = "tutor"
#: ``llm`` purpose of a tutor turn (``OPENAI_MODEL``): corrections need the
#: better model more than speed.
PURPOSE = "default"

#: Learner messages per conversation; the last one gets a goodbye.
MAX_TURNS = 8
#: Words in play per conversation.
TARGETS_RANGE = (3, 6)
DEFAULT_TARGETS = 5
#: Characters per learner message / per history entry.
MAX_MESSAGE = 500
MAX_HISTORY_TEXT = 1500
#: History entries sent to the model (the oldest are dropped first).
HISTORY_WINDOW = 12
MAX_CORRECTIONS_PER_TURN = 3
MAX_CORRECTIONS = 30
#: Longest side of a correction (words) after narrowing; longer ones would
#: make a card that asks for half a sentence.
MAX_CORRECTION_WORDS = 6
#: Completion token cap per turn (reply + translation + corrections, and the
#: reasoning tokens of a reasoning model).
MAX_COMPLETION_TOKENS = 1500
MAX_TOPIC = 80
#: Days of answers that count for "weak".
WEAK_WINDOW_DAYS = 60

#: Suggested topics on the phone (free text is allowed too).
TOPICS: tuple[str, ...] = ("Alltag", "Arbeit", "Wochenende", "Essen & Trinken", "Reisen", "Familie & Freunde")

_MAX_TARGET_WORDS = 3          # longer entries are sentences, not words to use
_MAX_TARGET_CHARS = 40

#: messages for the model → its raw reply text
CompleteFn = Callable[[list[dict]], str]


class TutorFailed(RuntimeError):
    """The tutor could not answer; the message can be shown as is.
    ``kind`` follows ``llm.LLMError`` (config, auth, quota, network, …)."""

    def __init__(self, message: str, kind: str = "unknown"):
        super().__init__(message)
        self.kind = kind


# ---------------------------------------------------------------------------
# Words in play
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Target:
    vocab_id: int
    de: str
    en: str
    reason: str                 # "due" | "weak" | "learning"
    box: Optional[int] = None

    def as_dict(self) -> dict:
        return asdict(self)


def _display(item: dict) -> str:
    return (item.get("de_mit_artikel") or item.get("de") or "").strip()


def _eligible(item: dict) -> bool:
    """A word or short phrase with a meaning (not a sentence, exercise or card)."""
    de = _display(item)
    if not de or not (item.get("en") or "").strip():
        return False
    if (item.get("word_type") or "") in (contrast.WORD_TYPE, "grammar"):
        return False
    return len(de) <= _MAX_TARGET_CHARS and len(de.split()) <= _MAX_TARGET_WORDS


def _load(con: sqlite3.Connection) -> dict[int, dict]:
    """Eligible items by id (``reader.load_items``: no exercises, no cards)."""
    return {it["id"]: it for it in reader.load_items(con) if _eligible(it)}


def _target(item: dict, reason: str) -> Target:
    return Target(item["id"], _display(item), (item.get("en") or "").strip(), reason, item.get("box"))


def _sample(ids: list[int], k: int, rng: random.Random, spread: int = 2) -> list[int]:
    """*k* ids from the first ``k * spread`` (in their order of urgency), so
    two conversations in a row don't always get the same words."""
    if k <= 0:
        return []
    head = ids[:max(k, k * spread)]
    picked = set(rng.sample(head, min(k, len(head))))
    return [i for i in head if i in picked]


def pick_targets(con: sqlite3.Connection, n: int = DEFAULT_TARGETS, *,
                 today: Optional[date] = None, rng: Optional[random.Random] = None) -> list[Target]:
    """Up to *n* words for a conversation: about half due today (most at risk
    first), then weak ones (lowest accuracy in the last
    :data:`WEAK_WINDOW_DAYS` days), then more due ones, then other words in
    boxes below ``srs.KNOWN_BOX``.  Reads only."""
    from german_pipeline import daily, storage

    lo, hi = TARGETS_RANGE
    n = max(lo, min(hi, int(n)))
    rng = rng or random.Random()
    today = today or srs.today()
    items = _load(con)

    plan = daily.today_plan(con, today=today)
    due = [v for v in plan.review_ids if v in items]
    cutoff = (datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
              - timedelta(days=WEAK_WINDOW_DAYS)).isoformat()
    weak = [r["id"] for r in storage.query_worst_items(
        con, cutoff, 60, default_pipeline_only=False, min_attempts=1)
        if r["acc_window"] < 1.0 and r["id"] in items]
    learning = sorted((it for it in items.values()
                       if it.get("box") is not None and it["box"] < srs.KNOWN_BOX),
                      key=lambda it: (it["box"], it.get("due_date") or "", it["id"]))

    chosen: list[Target] = []
    seen: set[int] = set()

    def take(ids: Iterable[int], reason: str, k: int) -> None:
        for vid in ids:
            if len(chosen) >= n or k <= 0:
                return
            if vid not in seen:
                seen.add(vid)
                chosen.append(_target(items[vid], reason))
                k -= 1

    half = (n + 1) // 2
    take(_sample(due, half, rng), "due", half)
    take(_sample([v for v in weak if v not in seen], n, rng), "weak", n)
    take(due, "due", n)
    take(_sample([it["id"] for it in learning if it["id"] not in seen], n, rng), "learning", n)
    return chosen[:n]


def load_targets(con: sqlite3.Connection, ids: Sequence[int]) -> list[Target]:
    """The targets for *ids* (in that order), skipping unknown or unusable ids."""
    items = _load(con)
    out, seen = [], set()
    for vid in ids:
        if vid in items and vid not in seen:
            seen.add(vid)
            out.append(_target(items[vid], "due" if _is_due(items[vid]) else "learning"))
    return out


def _is_due(item: dict) -> bool:
    due = item.get("due_date")
    return bool(due) and due <= srs.today().isoformat()


# ---------------------------------------------------------------------------
# Which target words the learner used (no LLM)
# ---------------------------------------------------------------------------

def _key(s: str) -> str:
    """Case-, space- and edge-punctuation-insensitive form of a phrase."""
    s = " ".join((s or "").replace("’", "'").split()).casefold()
    return s.strip(" .,;:!?\"'“”„‚‘()[]«»…-")


def _words(s: str) -> str:
    """Lower-case words of *s* joined by single spaces (punctuation dropped)."""
    return " ".join(re.findall(r"[\w']+", (s or "").replace("’", "'").casefold()))


#: Words a phrase can leave out when it is used: placeholders (``jdm.``,
#: ``etwas``), ``sich``, and the Reader's common function words (articles,
#: pronouns, prepositions, …), so "den" vs "dem" doesn't matter.
_PLACEHOLDERS = frozenset("""
    etwas etw jemand jemanden jemandem jemandes jd jdn jdm jds sich einander
""".split())
_PHRASE_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")


def _phrase_parts(item: dict) -> list[dict]:
    """The content words of a multi-word phrase with a verb, as single-word
    items for the Reader's matching (issue #92): ``"Den Rhythmus beibehalten"``
    → ``Rhythmus`` (noun) and ``beibehalten`` (verb).

    The verb is the last word when it looks like an infinitive (lower case,
    ends in ``-n``); capitalised words are nouns, other lower-case words get
    adjective forms (which include the word itself).  Placeholders and
    function words are dropped.  ``[]`` for single words and for phrases
    without such a verb ("auf jeden Fall"): those keep the exact match."""
    s = re.split(r"\s*(?:/|\(|=)\s*", _display(item))[0]
    words = _PHRASE_WORD.findall(s.replace("’", "'"))
    if len(words) < 2:
        return []
    verb = words[-1]
    if not verb.islower() or not verb.endswith("n") or verb in _PLACEHOLDERS:
        return []
    parts = [{"de": verb, "word_type": "verb"}]
    for w in words[:-1]:
        low = w.lower()
        if low in _PLACEHOLDERS or low in reader.COMMON_WORDS:
            continue
        parts.append({"de": w, "word_type": "noun" if w[:1].isupper() else "adjective"})
    return [{"id": -(i + 1), "de_mit_artikel": p["de"], "en": "", "notes": "", "plural": None,
             "box": None, "due_date": None, **p} for i, p in enumerate(parts)]


def _matched(lex: "reader.Lexicon", text: str) -> set[int]:
    """vocab_ids of *lex* found in *text*: the Reader's matching (inflected
    and split forms), and lower-case nouns too (people type that way on a
    phone)."""
    tokens, _ = reader.tokenize(text)
    reader.analyse_tokens(tokens, lex)
    found = set()
    for t in tokens:
        if t.kind != "word":
            continue
        vid = t.vocab_id
        if vid is None:
            vid = reader.match_word(t.text[:1].upper() + t.text[1:], lex, start=True)
        if vid is not None:
            found.add(vid)
    return found


def used_ids(con_or_items, targets: Sequence[Target], text: str) -> list[int]:
    """vocab_ids of *targets* used in *text*: inflected and split forms (the
    Reader's matching), lower-case nouns too (people type that way on a
    phone), and multi-word phrases: written out in full, or with all their
    content words in any form and order ("den Rhythmus beizubehalten",
    "ich behalte den Rhythmus bei" for "Den Rhythmus beibehalten").

    *con_or_items*: a connection, or the target items as ``reader.load_items``
    returns them (tests)."""
    if not text.strip() or not targets:
        return []
    ids = {t.vocab_id for t in targets}
    if isinstance(con_or_items, sqlite3.Connection):
        items = [it for it in reader.load_items(con_or_items) if it["id"] in ids]
    else:
        items = [it for it in con_or_items if it["id"] in ids]
    found = _matched(reader.build_lexicon(items), text)
    said = f" {_words(text)} "
    for it in items:
        if it["id"] in found:
            continue
        phrase = _words(chat_import.term_key(_display(it)))
        if " " in phrase and f" {phrase} " in said:
            found.add(it["id"])
            continue
        parts = _phrase_parts(it)
        if parts and _matched(reader.build_lexicon(parts), text) >= {p["id"] for p in parts}:
            found.add(it["id"])
    return [t.vocab_id for t in targets if t.vocab_id in found]


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """
You are a warm, patient German tutor chatting by text message with an adult learner
(about B1–B2; their other languages are English and Afrikaans).

Goal: a short, natural conversation in which the learner gets to USE these words from
their review list (German — English):
{targets}

Topic: {topic}

How to reply:
- Simple, natural German: 1–3 short sentences, at most about 45 words.
- React to what the learner said, keep it personal and light, then ask ONE question that
  makes the learner likely to use a word from the list they have not used yet. Prefer a
  question that calls up the word through context; you may use the word yourself if needed.
- If the learner writes English or asks how to say something, help briefly in German
  with the English in brackets.
- {turn_rule}

Corrections (only the learner's LAST message):
- List real problems: grammar, case or gender, verb forms, word order, word choice,
  spelling. Ignore style preferences, missing punctuation and lower-case nouns typed on a phone.
- One correction per problem, each as small as possible: "wrong" is usually 1–4 words
  (never the whole sentence) and "right" replaces exactly those words.
- At most 3, the most useful first. "corrections": [] when the message reads naturally.
- In your reply, use the natural version casually (recast it). Never say "wrong",
  "mistake", "error" or "incorrect"; a correction is simply a more natural way to say it.

Return one JSON object only:
{{"reply": "<your German reply>",
  "reply_en": "<English translation of your reply>",
  "corrections": [
    {{"wrong": "<the learner's words, copied exactly from their last message: only the few words that change>",
      "right": "<the natural replacement for exactly that span>",
      "sentence": "<the learner's sentence with this and any other corrections applied>",
      "sentence_en": "<English translation of that sentence>",
      "note": "<one short, kind English sentence on why, e.g. 'gehen forms its Perfekt with sein.'>"}}
  ]}}
""".strip()

_START = "[start]"
_FIRST_RULE = ("There is no learner message yet (the user message is \"[start]\"): greet the learner "
               "in one short sentence, set the scene for the topic and ask the first question. "
               "\"corrections\" must be [].")
_TURN_RULE = "This is learner message {turn} of {max_turns}."
_LAST_RULE = ("This is the learner's last message ({turn} of {max_turns}): reply warmly, ask no new "
              "question and say goodbye in one short sentence.")


@dataclass(frozen=True)
class Message:
    role: str                  # "tutor" | "learner"
    text: str


def build_messages(targets: Sequence[Target], topic: str, history: Sequence[Message],
                   message: Optional[str], *, turn: int, max_turns: int = MAX_TURNS) -> list[dict]:
    """Chat messages for one call: the system prompt with the words in play,
    the last :data:`HISTORY_WINDOW` history entries and the learner's new
    *message* (``None`` for the opening)."""
    words = "\n".join(f"- {t.de} — {t.en}" for t in targets) or "- (no words: just chat)"
    if message is None:
        rule = _FIRST_RULE
    elif turn >= max_turns:
        rule = _LAST_RULE.format(turn=turn, max_turns=max_turns)
    else:
        rule = _TURN_RULE.format(turn=turn, max_turns=max_turns)
    system = SYSTEM_PROMPT.format(
        targets=words, topic=(topic or "").strip() or "everyday life (choose something friendly)",
        turn_rule=rule)
    msgs = [{"role": "system", "content": system}]
    for m in list(history)[-HISTORY_WINDOW:]:
        text = m.text.strip()[:MAX_HISTORY_TEXT]
        if text:
            msgs.append({"role": "assistant" if m.role == "tutor" else "user", "content": text})
    msgs.append({"role": "user", "content": _START if message is None else message.strip()[:MAX_MESSAGE]})
    return msgs


def _default_complete(messages: list[dict]) -> str:
    """One JSON-mode call through :mod:`german_pipeline.llm` (capped tokens)."""
    from german_pipeline import llm      # lazily: needs python-dotenv (and openai to call)
    resp = llm.create(purpose=PURPOSE, messages=messages, response_format={"type": "json_object"},
                      reasoning_effort="low", max_completion_tokens=MAX_COMPLETION_TOKENS)
    usage = getattr(resp, "usage", None)
    if usage is not None:
        log.info("tutor turn: %s prompt + %s completion tokens",
                 getattr(usage, "prompt_tokens", "?"), getattr(usage, "completion_tokens", "?"))
    return resp.choices[0].message.content or ""


# ---------------------------------------------------------------------------
# The model's reply
# ---------------------------------------------------------------------------

@dataclass
class Correction:
    wrong: str
    right: str
    note: str = ""
    sentence: str = ""            # corrected sentence containing *right*
    sentence_en: str = ""
    original: str = ""            # the learner's message it came from

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def key(self) -> tuple[str, str]:
        return _key(self.wrong), _key(self.right)


@dataclass
class Reply:
    reply: str
    reply_en: str = ""
    corrections: list[Correction] = field(default_factory=list)


def _clean(v, limit: int) -> str:
    return " ".join(str(v).split())[:limit] if isinstance(v, (str, int, float)) else ""


def _find_span(text: str, part: str) -> Optional[str]:
    """*part* as written in *text* (case-insensitive, any spacing), or ``None``."""
    words = [re.escape(w) for w in part.split()]
    if not words:
        return None
    m = re.search(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", text, re.IGNORECASE)
    if m is None:          # the model may drop edge punctuation or quote around it
        core = _key(part)
        if not core:
            return None
        m = re.search(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in core.split()) + r"(?!\w)",
                      text, re.IGNORECASE)
    return m.group() if m else None


def narrow(wrong: str, right: str) -> tuple[str, str]:
    """Drop the words *wrong* and *right* share at the start and the end, so a
    card asks only for what changes (the model sometimes returns the whole
    sentence).  Each side keeps at least one word: ``"gehe Hause"`` →
    ``"gehe nach Hause"`` narrows to ``"Hause"`` → ``"nach Hause"``."""
    w, r = wrong.split(), right.split()
    keep = min(len(w), len(r)) - 1
    p = 0
    while p < keep and w[p] == r[p]:
        p += 1
    s = 0
    while p + s < keep and w[-1 - s] == r[-1 - s]:
        s += 1
    return " ".join(w[p:len(w) - s]), " ".join(r[p:len(r) - s])


def _count(text: str, part: str) -> int:
    return len(re.findall(rf"(?<!\w){re.escape(part)}(?!\w)", text)) if part else 0


def parse_correction(raw: dict, learner_message: str) -> Optional[Correction]:
    """A usable correction, or ``None``: both sides given and different, at
    most :data:`MAX_CORRECTION_WORDS` words once narrowed (:func:`narrow`),
    and the learner's part found in their message (taken as they wrote it)."""
    if not isinstance(raw, dict):
        return None
    wrong, right = _clean(raw.get("wrong"), 160), _clean(raw.get("right"), 160)
    if not wrong or not right or _key(wrong) == _key(right):
        return None
    sentence = _clean(raw.get("sentence"), 400)
    short_wrong, short_right = narrow(wrong, right)
    # The card's gap goes where the natural form first appears in the sentence:
    # keep the wider span when the short one appears there more than once.
    if not (sentence and _count(sentence, short_right) > 1 and _count(sentence, right) == 1):
        wrong, right = short_wrong, short_right
    if len(wrong.split()) > MAX_CORRECTION_WORDS or len(right.split()) > MAX_CORRECTION_WORDS:
        return None
    span = _find_span(learner_message, wrong)
    if span is None:
        return None
    if sentence and not contrast._contains(sentence, right):
        sentence = ""
    return Correction(
        wrong=span, right=right, note=_clean(raw.get("note"), 300),
        sentence=sentence, sentence_en=_clean(raw.get("sentence_en"), 400) if sentence else "",
        original=" ".join(learner_message.split())[:MAX_MESSAGE],
    )


def parse_reply(raw: str, learner_message: str = "") -> Reply:
    """The model's JSON as a :class:`Reply`, defensively.

    A plain-text answer (no JSON at all) is kept as the reply without
    corrections; broken JSON or an empty reply raises :class:`TutorFailed`.
    Corrections that can't be traced to the learner's message are dropped.
    """
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip())
    if not s:
        raise TutorFailed("The tutor sent an empty answer. Please send your message again.")
    if "{" not in s and not s.startswith("["):        # plain text: keep it as the reply
        return Reply(reply=_clean(s, 1200))
    try:
        data = json.loads(s[s.find("{"): s.rfind("}") + 1])
    except (ValueError, TypeError) as exc:
        raise TutorFailed("The tutor's answer came back garbled. Please send your message again.") from exc
    if not isinstance(data, dict):
        raise TutorFailed("The tutor's answer came back garbled. Please send your message again.")
    reply = _clean(data.get("reply"), 1200)
    if not reply:
        raise TutorFailed("The tutor sent an empty answer. Please send your message again.")
    corrections: list[Correction] = []
    raw_list = data.get("corrections")
    if learner_message.strip() and isinstance(raw_list, list):
        seen = set()
        for c in raw_list:
            fixed = parse_correction(c, learner_message)
            if fixed is not None and fixed.key not in seen:
                seen.add(fixed.key)
                corrections.append(fixed)
            if len(corrections) == MAX_CORRECTIONS_PER_TURN:
                break
    return Reply(reply=reply, reply_en=_clean(data.get("reply_en"), 1200), corrections=corrections)


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------

@dataclass
class TurnResult:
    reply: str
    reply_en: str
    corrections: list[Correction]
    used: list[int]
    turn: int                       # learner messages so far (0 for the opening)
    turns_left: int
    done: bool

    def as_dict(self) -> dict:
        d = asdict(self)
        d["corrections"] = [c.as_dict() for c in self.corrections]
        return d


def _call(messages: list[dict], learner_message: str, complete: Optional[CompleteFn]) -> Reply:
    complete = complete or _default_complete
    try:
        raw = complete(messages)
    except ImportError as exc:                 # API image without openai / python-dotenv
        raise TutorFailed("The tutor is not set up on this server (openai package missing).",
                          "config") from exc
    except TutorFailed:
        raise
    except RuntimeError as exc:                # llm.LLMError: a readable message
        raise TutorFailed(str(exc), getattr(exc, "kind", "unknown")) from exc
    return parse_reply(raw, learner_message)


def learner_turns(history: Sequence[Message]) -> int:
    return sum(1 for m in history if m.role == "learner")


def opening(targets: Sequence[Target], topic: str = "", *,
            complete: Optional[CompleteFn] = None) -> TurnResult:
    """The tutor's first message (one LLM call)."""
    r = _call(build_messages(targets, topic, [], None, turn=0), "", complete)
    return TurnResult(r.reply, r.reply_en, [], [], 0, MAX_TURNS, False)


def take_turn(con_or_items, targets: Sequence[Target], topic: str, history: Sequence[Message],
              message: str, *, complete: Optional[CompleteFn] = None) -> TurnResult:
    """Answer the learner's *message* (one LLM call) and say which target
    words it used.  Raises :class:`TutorFailed`, or ``ValueError`` when the
    conversation already has :data:`MAX_TURNS` learner messages."""
    message = " ".join(message.split())[:MAX_MESSAGE]
    if not message:
        raise ValueError("Write a message first.")
    turn = learner_turns(history) + 1
    if turn > MAX_TURNS:
        raise ValueError("This conversation is finished. Start a new one.")
    r = _call(build_messages(targets, topic, history, message, turn=turn), message, complete)
    return TurnResult(r.reply, r.reply_en, r.corrections, used_ids(con_or_items, targets, message),
                      turn, MAX_TURNS - turn, turn >= MAX_TURNS)


# ---------------------------------------------------------------------------
# End of the conversation
# ---------------------------------------------------------------------------

def _saved_cards(con: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """``{(wrong key, right key): vocab_id}`` for the contrast cards in the DB."""
    out: dict[tuple[str, str], int] = {}
    for vid, de, notes in con.execute(
            "SELECT id, de, notes FROM vocab_items WHERE word_type = ? ORDER BY id", (contrast.WORD_TYPE,)):
        wrong, _ = contrast.parse_notes(notes)
        if wrong and de:
            out.setdefault((_key(wrong), _key(de)), vid)
    return out


@dataclass
class SummaryCorrection(Correction):
    saved_id: Optional[int] = None   # already a contrast card


@dataclass
class Summary:
    used: list[int]
    unused: list[int]
    corrections: list[SummaryCorrection]
    learner_turns: int

    def as_dict(self) -> dict:
        return {"used": self.used, "unused": self.unused, "learner_turns": self.learner_turns,
                "corrections": [asdict(c) for c in self.corrections]}


def dedupe(corrections: Iterable[Correction]) -> list[Correction]:
    out, seen = [], set()
    for c in corrections:
        if c.key not in seen and all(c.key) and c.key[0] != c.key[1]:
            seen.add(c.key)
            out.append(c)
    return out


def summarize(con: sqlite3.Connection, targets: Sequence[Target], history: Sequence[Message],
              corrections: Iterable[Correction]) -> Summary:
    """Words used across the learner's messages, and the corrections without
    duplicates, each with ``saved_id`` when it is already a card.  Reads only."""
    text = "\n".join(m.text for m in history if m.role == "learner")
    used = used_ids(con, targets, text)
    saved = _saved_cards(con)
    out = [SummaryCorrection(**c.as_dict(), saved_id=saved.get(c.key)) for c in dedupe(corrections)]
    return Summary(used, [t.vocab_id for t in targets if t.vocab_id not in used], out,
                   learner_turns(history))


@dataclass
class SaveResult:
    wrong: str
    right: str
    added: bool
    duplicate: bool
    vocab_id: int

    def as_dict(self) -> dict:
        return asdict(self)


def save(con: sqlite3.Connection, corrections: Iterable[Correction]) -> list[SaveResult]:
    """Save *corrections* as contrast cards (one row each, source
    :data:`SOURCE`, ``word_type = "correction"``, the corrected sentence as
    the example with ``cloze`` = the natural form).  A correction already
    saved (same wrong and right) is reported as a duplicate.  Commits."""
    from german_pipeline import ingest_export, storage

    results: list[SaveResult] = []
    for c in dedupe(corrections):
        saved = _saved_cards(con)
        if c.key in saved:
            results.append(SaveResult(c.wrong, c.right, False, True, saved[c.key]))
            continue
        en = c.sentence_en or c.note or f"instead of “{c.wrong}”"
        # Never update an unrelated item that happens to have the same German + English.
        existing = {ingest_export.normalize_key(d or "") + "\x00" + ingest_export.normalize_key(e or "")
                    for d, e in con.execute("SELECT COALESCE(NULLIF(de_mit_artikel, ''), de), en "
                                            "FROM vocab_items")}
        if ingest_export.normalize_key(c.right) + "\x00" + ingest_export.normalize_key(en) in existing:
            en = f"{en} (instead of “{c.wrong}”)"
        approved = [chat_import.TriageItem(line=c.original or c.sentence or c.wrong, speaker="me",
                                           kind="correction", learn=True, german=c.right,
                                           note=f"instead of: {c.wrong}")]
        enriched = [{"deutsch": c.right, "deutsch_mit_artikel": c.right, "englisch": en,
                     "afrikaans": "", "hinweise": c.note}]
        rows = chat_import.build_rows(approved, enriched)   # notes: "<note> · instead of: <wrong>"
        ingest_export.upsert_vocab_items(con, rows, SOURCE)  # commits
        row = rows[0]
        found = con.execute("SELECT id FROM vocab_items WHERE de_mit_artikel = ? AND en = ? "
                            "ORDER BY id DESC LIMIT 1", (row["de_mit_artikel"], row["en"])).fetchone()
        if found is None:                                     # pragma: no cover - upsert always writes
            raise RuntimeError("The correction was not saved.")
        vid = found[0]
        con.execute("UPDATE vocab_items SET word_type = ?, enriched_at = COALESCE(enriched_at, ?) "
                    "WHERE id = ?", (contrast.WORD_TYPE,
                                     datetime.now(timezone.utc).replace(microsecond=0).isoformat(), vid))
        if c.sentence and c.sentence not in storage.fetch_existing_example_sentences(con, vid):
            storage.insert_example(con, vocab_id=vid, de_sentence=c.sentence, en_sentence=c.sentence_en,
                                   difficulty=2, style_tag=EXAMPLE_STYLE, cloze=c.right)
        con.commit()
        results.append(SaveResult(c.wrong, c.right, True, False, vid))
    return results
