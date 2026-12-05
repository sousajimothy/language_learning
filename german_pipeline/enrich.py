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

Languages (issue #105)
----------------------
Items are batched per language (``vocab_items.language``) and each language
has its own prompt (:func:`system_prompt`).  German keeps the prompt and the
fields above, unchanged.  French also fills, where empty: the dictionary form
with its article (``de_mit_artikel``, elided where French elides), the
English (``en``), and ``notes`` with the part of speech and gender ("noun,
masculine"), the feminine form of adjectives and remarks such as an
aspirated h, an irregular plural or a false friend.  The examples are at the
item's CEFR level when its source names one (``...:A1``, ``..._b2``, see
:func:`item_level`), else at A2.  An Afrikaans translation (``af``) is asked
for only with ``afrikaans=True`` (CLI ``enrich --afrikaans``); it is off by
default.  The French text goes in the ``de`` / ``de_sentence`` columns, like
every language (``docs/LANGUAGES.md``).

Every OpenAI call goes through :mod:`german_pipeline.llm`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from german_pipeline import languages, llm, storage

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

GENDERS: tuple[str, ...] = ("masculine", "feminine")
#: Default level of example sentences when the item's source names none.
DEFAULT_EXAMPLE_LEVEL = "A2"
_MAX_NOTES = 240


def _other_language_prompt(profile: "languages.Profile", afrikaans: bool) -> str:
    """Prompt for a language other than German (French, #105), built from
    its profile.  The example key is the language code (``"fr"``)."""
    name, code = profile.prompt.get("language", profile.name), profile.code
    articles = " / ".join(profile.article_choices)
    elision = (f' Elide where {name} elides ("{profile.with_article(profile.elides[0], "ami")}", '
               f'"{profile.with_article(profile.elides[-1], "école")}"), but not before an aspirated h '
               f'("{profile.with_article(profile.elides[0], "héros")}").') if profile.elides else ""
    af_field = '"af": <string>, ' if afrikaans else ""
    af_rule = "- af: the Afrikaans translation of the item.\n" if afrikaans else ""
    return f"""\
You are a careful {name} linguist preparing data for a vocabulary trainer for
English speakers. For each item you get its id, the {name} entry (de; de_mit_artikel
may repeat it), the English meaning (en, may be empty), free-text notes and the
CEFR level (level, may be empty). Return ONLY a JSON object:

{{"items": [{{"id": <int>, "word_type": <string>, "with_article": <string or null>,
  "gender": <string or null>, "plural": <string or null>, "feminine": <string or null>,
  "en": <string>, {af_field}"notes": <string>,
  "examples": [{{"{code}": <string>, "en": <string>, "cloze": <string>}}]}}]}}

Rules:
- One output entry per input id, same ids.
- word_type: exactly one of {", ".join(WORD_TYPES)}. Classify the entry as a
  whole: a complete sentence or question is "sentence"; a multi-word
  expression or idiom is "phrase"; an infinitive (also pronominal) is "verb".
- with_article: only for nouns, the dictionary form with the definite article
  ({articles}).{elision} null otherwise.
- gender: only for nouns, "masculine" or "feminine". null otherwise.
- plural: only for nouns, the plural with its article, e.g. "les chevaux".
  null if the noun has no plural or the item is not a noun.
- feminine: only for adjectives, the feminine singular, e.g. "grande",
  "heureuse". null otherwise.
- en: the English meaning (keep the given one if it is right).
{af_rule}- notes: short English notes for a learner, only what helps: an aspirated h,
  an irregular plural, a false friend, a register (formal, slang). "" if nothing.
- examples: 1 or 2 short, natural {name} sentences at the item's CEFR level
  (level; {DEFAULT_EXAMPLE_LEVEL} when empty) that use the item in the meaning given by "en".
  For word_type "sentence" return [].
  - "en": English translation of the example sentence.
  - "cloze": the exact substring of the example that realises the item, as it
    appears there (with its article or determiner for nouns, the conjugated
    form for verbs), to be blanked in a gap-fill drill.
- Correct {name} spelling, accents and grammar. Do not invent meanings.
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
    # Languages other than German (#105); filled only where empty.
    article_form: Optional[str] = None   # dictionary form with article -> de_mit_artikel
    en: Optional[str] = None
    af: Optional[str] = None
    notes: Optional[str] = None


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

def pending_items(con: sqlite3.Connection, limit: Optional[int] = None,
                  language: Optional[str] = None) -> list[dict]:
    """Vocab items not enriched yet (``enriched_at IS NULL``), by id, with
    their ``language`` and ``source`` (only *language*'s when given).

    Works on a DB that has not been migrated to schema v2 yet (no
    ``enriched_at`` / ``plural`` columns): then every item is pending.  This
    lets the dry run use a read-only connection.
    """
    cols = {row[1] for row in con.execute("PRAGMA table_info(vocab_items)")}
    migrated = "enriched_at" in cols
    has_language = "language" in cols
    where, params = [], []
    if migrated:
        where.append("enriched_at IS NULL")
    if language is not None:
        if has_language:
            where.append("language = ?")
            params.append(language)
        elif language != storage.DEFAULT_LANGUAGE:
            return []
    sql = (
        "SELECT id, de, de_mit_artikel, en, notes, word_type, "
        + ("plural, " if migrated else "NULL, ")
        + ("language, " if has_language else f"'{storage.DEFAULT_LANGUAGE}', ")
        + "source FROM vocab_items "
        + (f"WHERE {' AND '.join(where)} " if where else "")
        + "ORDER BY id"
    )
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    keys = ("id", "de", "de_mit_artikel", "en", "notes", "word_type", "plural", "language", "source")
    return [dict(zip(keys, row)) for row in con.execute(sql, params).fetchall()]


def _language(item: dict) -> str:
    return item.get("language") or storage.DEFAULT_LANGUAGE


def batches(items: list[dict], size: int) -> list[list[dict]]:
    """Batches of at most *size* items, each of one language (German first,
    items in their given order within a language)."""
    by_language: dict[str, list[dict]] = {}
    for it in items:
        by_language.setdefault(_language(it), []).append(it)
    out: list[list[dict]] = []
    for code in sorted(by_language, key=lambda c: (c != storage.DEFAULT_LANGUAGE, c)):
        group = by_language[code]
        out += [group[i:i + size] for i in range(0, len(group), size)]
    return out


_LEVEL_RE = re.compile(r"(?:^|[^a-z0-9])(a1|a2|b1|b2|c1|c2)$", re.IGNORECASE)


def item_level(item: dict) -> Optional[str]:
    """The CEFR level an item's source names at its end (``cefr:fr:A1``,
    ``pipeline:fr_b2``), upper-case; ``None`` when it names none."""
    m = _LEVEL_RE.search((item.get("source") or "").strip())
    return m.group(1).upper() if m else None


# ---------------------------------------------------------------------------
# Prompt + cost estimate
# ---------------------------------------------------------------------------

def system_prompt(language: str = storage.DEFAULT_LANGUAGE, *, afrikaans: bool = False) -> str:
    """The prompt for a batch of *language* items.  German: :data:`SYSTEM_PROMPT`
    (unchanged; German items already have Afrikaans from their import)."""
    if language == storage.DEFAULT_LANGUAGE:
        return SYSTEM_PROMPT
    return _other_language_prompt(languages.get(language), afrikaans)


def user_message(batch: Iterable[dict]) -> str:
    batch = list(batch)
    german = all(_language(it) == storage.DEFAULT_LANGUAGE for it in batch)
    payload = []
    for it in batch:
        entry = {k: (it.get(k) or "") for k in ("id", "de", "de_mit_artikel", "en", "notes")}
        if not german:
            entry["level"] = item_level(it) or ""
        payload.append(entry)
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
    chars = sum(len(system_prompt(_language(b[0]))) + len(user_message(b)) for b in groups)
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


def parse_response(text: str, batch: list[dict], *,
                   afrikaans: bool = False) -> tuple[list[Proposal], dict[int, str]]:
    """Validate the model's JSON for *batch* (one language).

    Returns ``(proposals, rejected)``.  An item is rejected (and stays
    pending) when it is missing or its word_type is invalid.  Bad examples
    (no cloze, or a cloze that is not a substring of the sentence) are
    dropped individually; the item itself is still accepted.
    Raises ``ValueError`` when the text is not the expected JSON at all.
    Languages other than German also bring the article form, English,
    notes and (with *afrikaans*) Afrikaans (:func:`_other_fields`).
    """
    language = _language(batch[0]) if batch else storage.DEFAULT_LANGUAGE
    sentence_key = "de" if language == storage.DEFAULT_LANGUAGE else language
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
            de, en, cloze = (_clean(ex.get(sentence_key)), _clean(ex.get("en")),
                             _clean(ex.get("cloze")))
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
        extra = {} if language == storage.DEFAULT_LANGUAGE else \
            _other_fields(e, wt, languages.get(language), afrikaans, dropped)
        proposals.append(Proposal(vid, wt, plural, tuple(examples), tuple(dropped), **extra))
    return proposals, rejected


def _other_fields(e: dict, word_type: str, profile: "languages.Profile", afrikaans: bool,
                  dropped: list[str]) -> dict:
    """Article form, English, Afrikaans and notes of one item in a language
    other than German.  The article form is normalised with the profile
    ("le école" -> "l'école"); one that has no article of the language is
    dropped.  The gender follows ``le`` / ``la`` when the article shows it."""
    article_form = gender = None
    if word_type == "noun":
        form = _clean(e.get("with_article"))
        parsed = profile.split_article(form) if form else None
        if parsed is None:
            if form:
                dropped.append(f"with_article {form!r}: no {profile.name} article")
        else:
            article, noun = parsed
            article_form = (profile.with_article(article, noun) if article in profile.elides
                            else f"{article}{noun}" if article.endswith("'") else f"{article} {noun}")
            gender = profile.gender_of(article) if article in profile.article_choices else None
        said = _clean(e.get("gender")).lower()
        if gender is None and said in GENDERS:
            gender = said
        elif gender and said in GENDERS and said != gender:
            dropped.append(f"gender {said!r} does not match {article_form!r}")
    feminine = _clean(e.get("feminine")) if word_type == "adjective" else ""
    parts = []
    if word_type == "noun":
        parts.append(f"noun, {gender}" if gender else "noun")
    elif word_type == "adjective" and feminine and feminine.lower() not in ("null", "none"):
        parts.append(f"adjective, feminine: {feminine}")
    remark = _clean(e.get("notes"))
    if remark and remark.lower() not in ("null", "none", "-"):
        parts.append(remark[:_MAX_NOTES])
    return {
        "article_form": article_form,
        "en": _clean(e.get("en")) or None,
        "af": (_clean(e.get("af")) or None) if afrikaans else None,
        "notes": "; ".join(parts) or None,
    }


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------

def request_batch(batch: list[dict], *, model: Optional[str] = None,
                  afrikaans: bool = False) -> BatchResult:
    """Ask the model about *batch* (one language); nothing is written.
    Raises LLMError."""
    language = _language(batch[0]) if batch else storage.DEFAULT_LANGUAGE
    resp = llm.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt(language, afrikaans=afrikaans)},
            {"role": "user", "content": user_message(batch)},
        ],
        response_format={"type": "json_object"},
    )
    text = resp.choices[0].message.content or ""
    usage = getattr(resp, "usage", None)
    try:
        proposals, rejected = parse_response(text, batch, afrikaans=afrikaans)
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
    skipped.  Other languages (#105): ``de_mit_artikel`` is set where empty
    or the bare word, ``en`` / ``af`` where empty; ``notes`` are added after
    existing notes.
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
        if any(v is not None for v in (p.article_form, p.en, p.af, p.notes)):
            con.execute(
                "UPDATE vocab_items SET "
                "  de_mit_artikel = CASE WHEN ? IS NOT NULL AND (de_mit_artikel IS NULL "
                "    OR TRIM(de_mit_artikel) IN ('', TRIM(COALESCE(de, '')))) "
                "    THEN ? ELSE de_mit_artikel END, "
                "  en = COALESCE(NULLIF(en, ''), ?), "
                "  af = COALESCE(NULLIF(af, ''), ?), "
                "  notes = CASE WHEN ? IS NULL THEN notes "
                "    WHEN notes IS NULL OR TRIM(notes) = '' THEN ? "
                "    WHEN INSTR(notes, ?) > 0 THEN notes "
                "    ELSE notes || ' · ' || ? END "
                "WHERE id = ?",
                (p.article_form, p.article_form, p.en, p.af,
                 p.notes, p.notes, p.notes or "", p.notes, p.vocab_id),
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
    afrikaans: bool = False,
) -> RunSummary:
    """Enrich *items* batch by batch, committing after each batch.

    A fatal API problem (bad key, no credit, unknown model) stops the run;
    other failures skip that batch, whose items stay pending for next time.
    *request* is injectable for tests.  *on_batch(index, total, result)* is
    called after each successful batch.  Batches hold one language each;
    *afrikaans* asks for Afrikaans in languages other than German.
    """
    summary = RunSummary()
    groups = batches(items, batch_size)
    for i, batch in enumerate(groups, start=1):
        try:
            kw = {"afrikaans": True} if afrikaans and _language(batch[0]) != storage.DEFAULT_LANGUAGE else {}
            result = request(batch, model=model, **kw)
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
