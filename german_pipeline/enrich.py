"""
german_pipeline.enrich
~~~~~~~~~~~~~~~~~~~~~~
Backfill ``word_type``, ``plural`` (nouns) and 1-2 example sentences for
existing vocab items (issue #39).

* **Batched**: items go to the model in batches (one request per batch).
* **Resumable**: an item is done once ``vocab_items.enriched_at`` is set.
  Each batch is committed on its own, so an interrupted or failed run keeps
  everything written so far and the next run picks up the remaining items.
* **Never overwrites**: ``word_type`` and ``plural`` are only filled where
  empty; examples whose German sentence is already stored are skipped.
* **Dry run / preview**: :func:`estimate` counts the work and estimates the
  cost without any API call; :func:`request_batch` returns proposals that
  can be shown before anything is written.

Every OpenAI call goes through :mod:`german_pipeline.llm`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from german_pipeline import llm, storage

WORD_TYPES: tuple[str, ...] = (
    "noun", "verb", "adjective", "adverb", "preposition", "conjunction",
    "pronoun", "numeral", "interjection", "phrase", "sentence",
)
STYLE_TAG = "llm"
DEFAULT_BATCH_SIZE = 20
MAX_EXAMPLES = 2

#: USD per 1M tokens (input, output).  Estimates only — check
#: https://developers.openai.com/api/docs/pricing; override with the CLI
#: options --price-in / --price-out for other models.
PRICES_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-6-luna": (0.10, 0.50),
}

#: Rough output size per item (word_type + plural + two short examples with
#: translation and cloze target, as JSON).
EST_OUTPUT_TOKENS_PER_ITEM = 110
#: Characters per token used for the up-front estimate (German + JSON).
CHARS_PER_TOKEN = 3.5

#: LLMError kinds that make every further request fail too: stop the run.
FATAL_KINDS = frozenset({"config", "auth", "model", "quota", "permission"})

SYSTEM_PROMPT = f"""\
You are a careful German linguist preparing data for a vocabulary trainer.
For each item you get its id, the German entry (de, de_mit_artikel), the
English meaning (en) and free-text notes. Return ONLY a JSON object:

{{"items": [{{"id": <int>, "word_type": <string>, "plural": <string or null>,
  "examples": [{{"de": <string>, "en": <string>, "cloze": <string>}}]}}]}}

Rules:
- One output entry per input id, same ids.
- word_type: exactly one of {", ".join(WORD_TYPES)}. Classify the entry as a
  whole: a complete sentence or question is "sentence"; a multi-word
  expression, idiom or collocation is "phrase"; a noun with its article is
  "noun"; an infinitive (also reflexive or separable) is "verb".
- plural: only for nouns, the nominative plural with article, e.g.
  "die Hunde". null if the noun has no plural, is already plural, or the
  item is not a noun.
- examples: 1 or 2 short, natural sentences (A2-B1 level) that use the
  item in the meaning given by "en". For word_type "sentence" return [].
  - "en": English translation of the example sentence.
  - "cloze": the exact substring of the example "de" that realises the item,
    inflected exactly as it appears there, to be blanked in a gap-fill drill.
    For nouns include the article or determiner as it appears (e.g.
    "den Hund"). For separable verbs use the conjugated part only if the
    sentence keeps the verb together (prefer an infinitive or perfect
    construction so the item appears as one substring).
- Correct German spelling and grammar. Do not invent meanings.
"""


@dataclass(frozen=True)
class Example:
    de: str
    en: str
    cloze: str


@dataclass(frozen=True)
class Proposal:
    vocab_id: int
    word_type: str
    plural: Optional[str]
    examples: tuple[Example, ...] = ()
    #: Examples the model returned that were dropped, with the reason.
    dropped: tuple[str, ...] = ()


@dataclass
class BatchResult:
    proposals: list[Proposal]
    #: vocab_id -> reason the item was not usable (it stays pending).
    rejected: dict[int, str]
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class RunSummary:
    batches: int = 0
    items_written: int = 0
    examples_written: int = 0
    rejected: dict[int, str] = field(default_factory=dict)
    failed_batches: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    stopped: Optional[str] = None


# ---------------------------------------------------------------------------
# Selecting work
# ---------------------------------------------------------------------------

def pending_items(con: sqlite3.Connection, limit: Optional[int] = None) -> list[dict]:
    """Vocab items not enriched yet (``enriched_at IS NULL``), by id.

    Works on a DB that has not been migrated to schema v2 yet (no
    ``enriched_at`` / ``plural`` columns): then every item is pending.  This
    lets the dry run use a read-only connection.
    """
    cols = {row[1] for row in con.execute("PRAGMA table_info(vocab_items)")}
    migrated = "enriched_at" in cols
    sql = (
        "SELECT id, de, de_mit_artikel, en, notes, word_type, "
        + ("plural " if migrated else "NULL ")
        + "FROM vocab_items "
        + ("WHERE enriched_at IS NULL " if migrated else "")
        + "ORDER BY id"
    )
    params: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    keys = ("id", "de", "de_mit_artikel", "en", "notes", "word_type", "plural")
    return [dict(zip(keys, row)) for row in con.execute(sql, params).fetchall()]


def batches(items: list[dict], size: int) -> list[list[dict]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


# ---------------------------------------------------------------------------
# Prompt + cost estimate
# ---------------------------------------------------------------------------

def user_message(batch: Iterable[dict]) -> str:
    payload = [
        {k: (it.get(k) or "") for k in ("id", "de", "de_mit_artikel", "en", "notes")}
        for it in batch
    ]
    return json.dumps({"items": payload}, ensure_ascii=False)


def estimate(
    items: list[dict],
    batch_size: int = DEFAULT_BATCH_SIZE,
    *,
    model: Optional[str] = None,
    price_in: Optional[float] = None,
    price_out: Optional[float] = None,
) -> dict:
    """Work and cost estimate without calling the API.

    Returns ``items``, ``batches``, ``input_tokens``, ``output_tokens``,
    ``model``, ``price_in`` / ``price_out`` (USD per 1M tokens, ``None`` when
    unknown) and ``cost_usd`` (``None`` when a price is unknown).
    """
    model = model or llm.model_for()
    known_in, known_out = PRICES_PER_1M.get(model, (None, None))
    price_in = known_in if price_in is None else price_in
    price_out = known_out if price_out is None else price_out

    groups = batches(items, batch_size)
    chars = sum(len(SYSTEM_PROMPT) + len(user_message(b)) for b in groups)
    input_tokens = int(chars / CHARS_PER_TOKEN)
    output_tokens = EST_OUTPUT_TOKENS_PER_ITEM * len(items)
    cost = None
    if price_in is not None and price_out is not None:
        cost = (input_tokens * price_in + output_tokens * price_out) / 1_000_000
    return {
        "items": len(items), "batches": len(groups),
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "model": model, "price_in": price_in, "price_out": price_out,
        "cost_usd": cost,
    }


def cost_usd(input_tokens: int, output_tokens: int, model: Optional[str] = None,
             price_in: Optional[float] = None, price_out: Optional[float] = None
             ) -> Optional[float]:
    known_in, known_out = PRICES_PER_1M.get(model or llm.model_for(), (None, None))
    pi = known_in if price_in is None else price_in
    po = known_out if price_out is None else price_out
    if pi is None or po is None:
        return None
    return (input_tokens * pi + output_tokens * po) / 1_000_000


# ---------------------------------------------------------------------------
# Parsing + validation
# ---------------------------------------------------------------------------

def _clean(s) -> str:
    return " ".join(str(s).split()) if s is not None else ""


def parse_response(text: str, batch: list[dict]) -> tuple[list[Proposal], dict[int, str]]:
    """Validate the model's JSON for *batch*.

    Returns ``(proposals, rejected)``.  An item is rejected (and stays
    pending) when it is missing or its word_type is invalid.  Bad examples
    (no cloze, or a cloze that is not a substring of the sentence) are
    dropped individually; the item itself is still accepted.
    Raises ``ValueError`` when the text is not the expected JSON at all.
    """
    data = llm.parse_json(text)
    entries = data.get("items") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("response has no 'items' list")

    by_id: dict[int, dict] = {}
    for e in entries:
        if isinstance(e, dict):
            try:
                by_id[int(e.get("id"))] = e
            except (TypeError, ValueError):
                continue

    proposals: list[Proposal] = []
    rejected: dict[int, str] = {}
    for it in batch:
        vid = it["id"]
        e = by_id.get(vid)
        if e is None:
            rejected[vid] = "missing from response"
            continue
        wt = _clean(e.get("word_type")).lower()
        if wt not in WORD_TYPES:
            rejected[vid] = f"invalid word_type {wt!r}"
            continue

        plural = _clean(e.get("plural")) or None
        if wt != "noun" or (plural and plural.lower() in ("null", "none", "-")):
            plural = None

        examples: list[Example] = []
        dropped: list[str] = []
        raw = e.get("examples") or []
        for ex in raw if isinstance(raw, list) else []:
            if not isinstance(ex, dict):
                continue
            de, en, cloze = _clean(ex.get("de")), _clean(ex.get("en")), _clean(ex.get("cloze"))
            if not de:
                continue
            if not cloze or cloze.lower() not in de.lower():
                dropped.append(f"{de!r}: cloze {cloze!r} not in sentence")
                continue
            if cloze.lower() == de.lower().rstrip(".!?"):
                dropped.append(f"{de!r}: cloze is the whole sentence")
                continue
            if any(x.de == de for x in examples):
                continue
            examples.append(Example(de=de, en=en, cloze=cloze))
            if len(examples) == MAX_EXAMPLES:
                break
        if wt == "sentence":
            examples = []
        proposals.append(Proposal(vid, wt, plural, tuple(examples), tuple(dropped)))
    return proposals, rejected


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------

def request_batch(batch: list[dict], *, model: Optional[str] = None) -> BatchResult:
    """Ask the model about *batch*; nothing is written.  Raises LLMError."""
    resp = llm.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_message(batch)},
        ],
        response_format={"type": "json_object"},
    )
    text = resp.choices[0].message.content or ""
    usage = getattr(resp, "usage", None)
    try:
        proposals, rejected = parse_response(text, batch)
    except (ValueError, json.JSONDecodeError) as exc:
        raise llm.LLMError(f"Could not read the model's reply: {exc}", "unknown",
                           text[:500]) from exc
    return BatchResult(
        proposals, rejected,
        input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
        output_tokens=getattr(usage, "completion_tokens", 0) or 0,
    )


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def apply(con: sqlite3.Connection, proposals: Iterable[Proposal],
          now: Optional[str] = None) -> tuple[int, int]:
    """Write *proposals*; returns ``(items, examples)`` written.  No commit.

    ``word_type`` / ``plural`` are only set where empty.  ``enriched_at`` marks
    the item as done.  Example sentences already stored for the item are
    skipped.
    """
    now = now or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    n_items = n_examples = 0
    for p in proposals:
        con.execute(
            "UPDATE vocab_items SET "
            "  word_type = COALESCE(NULLIF(word_type, ''), ?), "
            "  plural = COALESCE(NULLIF(plural, ''), ?), "
            "  enriched_at = ? "
            "WHERE id = ?",
            (p.word_type, p.plural, now, p.vocab_id),
        )
        n_items += 1
        existing = storage.fetch_existing_example_sentences(con, p.vocab_id)
        for ex in p.examples:
            if ex.de in existing:
                continue
            storage.insert_example(
                con, vocab_id=p.vocab_id, de_sentence=ex.de, en_sentence=ex.en,
                difficulty=2, style_tag=STYLE_TAG, cloze=ex.cloze,
            )
            existing.add(ex.de)
            n_examples += 1
    return n_items, n_examples


def run(
    con: sqlite3.Connection,
    items: list[dict],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    model: Optional[str] = None,
    request: Callable[..., BatchResult] = request_batch,
    on_batch: Optional[Callable[[int, int, BatchResult], None]] = None,
) -> RunSummary:
    """Enrich *items* batch by batch, committing after each batch.

    A fatal API problem (bad key, no credit, unknown model) stops the run;
    other failures skip that batch, whose items stay pending for next time.
    *request* is injectable for tests.  *on_batch(index, total, result)* is
    called after each successful batch.
    """
    summary = RunSummary()
    groups = batches(items, batch_size)
    for i, batch in enumerate(groups, start=1):
        try:
            result = request(batch, model=model)
        except llm.LLMError as exc:
            if exc.kind in FATAL_KINDS:
                summary.stopped = str(exc)
                break
            summary.failed_batches.append(f"batch {i}: {exc}")
            continue
        try:
            n_items, n_examples = apply(con, result.proposals)
            con.commit()
        except Exception:
            con.rollback()
            raise
        summary.batches += 1
        summary.items_written += n_items
        summary.examples_written += n_examples
        summary.rejected.update(result.rejected)
        summary.input_tokens += result.input_tokens
        summary.output_tokens += result.output_tokens
        if on_batch:
            on_batch(i, len(groups), result)
    return summary
