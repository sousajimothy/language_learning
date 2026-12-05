"""
german_pipeline.explainers
~~~~~~~~~~~~~~~~~~~~~~~~~~
Grammar explainers with short exercises (issue #42), starting with
Konjunktiv II, and the Grammar hub that lists them (issue #104).

An explainer (a grammar *topic*) is two files in its language's folder,
``de/`` or ``fr/`` (the folder name is the language code):

* ``<name>.json`` — the curated exercises (see below) plus a title, a one-line
  summary, the instructions shown with each exercise kind and the rules the
  feedback explains;
* ``<name>.html`` — the explainer page itself, self-contained (no external
  files).  The phone app serves it at ``/app/explainers/<slug>``
  (``german_pipeline.api``) and the Streamlit Explainers page embeds the same
  file, so there is one copy.

Every ``<language>/*.json`` file here is picked up automatically; adding an
explainer needs no code change (see ``README.md`` in this folder).

The Grammar hub
---------------
Each JSON names the topic's ``level`` (``A1`` to ``B2``), its ``group``
(e.g. "Verbs") and its ``order`` within the group.  :func:`hub` groups a
language's topics by level and group with progress per topic and per level;
a level without topics is listed empty (the phone shows "coming soon").

Exercises
---------
Two kinds, two drill types shared by every explainer:

``grammar_form`` (``"kind": "form"``)
    Typed: the sentence with gaps for the parts in ``{braces}``, a hint line
    ``(haben — If only I had more time!)``.  The parts are typed in one
    field, in any order (``würde warten``), and each word is graded like a
    typed cloze answer (small typos, ae/oe/ue/ss).  The gold answer is the
    parts joined by ``" … "`` (``"würde … warten"``).

``grammar_choice`` (``"kind": "choice"``)
    Two whole sentences, ``de`` (natural) and ``wrong``; the learner picks
    one.  Graded like the other multiple-choice drills.

Wrong answers get the exercise's ``rule`` as the feedback note.

How exercises reach the review queue
------------------------------------
An exercise becomes a ``vocab_items`` row (``source = "explainer:<slug>"``,
``lemma`` = exercise id, ``de`` = the plain sentence) the first time it is
answered (:func:`ensure_item`), so nothing is written for exercises never
tried and the daily plan never offers one as a "new word" before the
explainer was read.  From then on it is an ordinary item: its answers are
saved with ``storage.record_attempt`` and it comes back in the daily plan
as a review with the same drill.  The drill is found from the row by
:func:`exercise_for` (source + sentence), so the API stays stateless.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

DIR = Path(__file__).resolve().parent

#: The hub's levels, in order.  Every topic has one of them.
LEVELS: tuple[str, ...] = ("A1", "A2", "B1", "B2")
#: Groups listed first, in this order; other groups follow alphabetically.
GROUPS: tuple[str, ...] = ("Nouns and articles", "Verbs", "Building sentences",
                           "Describing things")

#: ``vocab_items.source`` prefix of exercise rows.
SOURCE_PREFIX = "explainer:"
FORM = "grammar_form"
CHOICE = "grammar_choice"
DRILL_TYPES: tuple[str, ...] = (FORM, CHOICE)
#: Exercises per practice set on the phone.
SET_SIZE = 8

_GAP = "____"


@dataclass(frozen=True)
class Exercise:
    id: str
    kind: str                     # "form" or "choice"
    sentence: str                 # plain sentence (form) / the natural sentence (choice)
    parts: tuple[str, ...]        # form: the words in the gaps, in sentence order
    en: str
    hint: str
    rule: str                     # rule text shown with a wrong answer
    wrong: Optional[str]          # choice: the less natural sentence
    prompt_text: str              # form: sentence with gaps; choice: the English sentence

    @property
    def drill_type(self) -> str:
        return FORM if self.kind == "form" else CHOICE

    @property
    def gold(self) -> str:
        from german_pipeline.drills import CLOZE_PART_SEP
        return CLOZE_PART_SEP.join(self.parts) if self.kind == "form" else self.sentence

    @property
    def prompt(self) -> str:
        if self.kind == "form":
            hint = " — ".join(x for x in (self.hint, self.en) if x)
        else:
            hint = self.hint
        return f"{self.prompt_text}\n  ({hint})" if hint else self.prompt_text

    @property
    def choices(self) -> Optional[list[str]]:
        """The two sentences in a fixed order per exercise (no randomness used)."""
        if self.kind != "choice":
            return None
        pair = [self.sentence, self.wrong or ""]
        return pair[::-1] if zlib.crc32(self.id.encode()) & 1 else pair


@dataclass(frozen=True)
class Explainer:
    slug: str
    title: str
    summary: str
    page: Path
    instructions: dict
    exercises: tuple[Exercise, ...]
    language: str = "de"          # ``vocab_items.language`` of its exercise rows (#100)
    level: str = "B1"             # one of LEVELS (#104)
    group: str = "Verbs"          # hub group within the level
    order: int = 0                # position within the group

    @property
    def sort_key(self) -> tuple:
        return (LEVELS.index(self.level), _group_key(self.group), self.order, self.title)

    @property
    def source(self) -> str:
        return SOURCE_PREFIX + self.slug

    def exercise(self, exercise_id: str) -> Optional[Exercise]:
        return next((e for e in self.exercises if e.id == exercise_id), None)

    def instruction(self, drill_type: str) -> Optional[str]:
        return self.instructions.get("form" if drill_type == FORM else "choice")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def parse_gaps(marked: str) -> tuple[str, tuple[str, ...], str]:
    """``"Ich {würde} {warten}."`` → plain sentence, parts, sentence with gaps."""
    parts, plain, gapped, i = [], "", "", 0
    while i < len(marked):
        if marked[i] == "{":
            j = marked.index("}", i)
            word = marked[i + 1:j].strip()
            parts.append(word)
            plain += word
            gapped += _GAP
            i = j + 1
        else:
            plain += marked[i]
            gapped += marked[i]
            i += 1
    return plain.strip(), tuple(parts), gapped.strip()


def _exercise(raw: dict, rules: dict) -> Exercise:
    rule = rules.get(raw.get("rule", ""), raw.get("rule", ""))
    if raw["kind"] == "form":
        plain, parts, gapped = parse_gaps(raw["de"])
        return Exercise(raw["id"], "form", plain, parts, raw.get("en", ""), raw.get("hint", ""),
                        rule, None, gapped)
    if raw["kind"] == "choice":
        return Exercise(raw["id"], "choice", raw["de"].strip(), (), raw.get("en", ""),
                        raw.get("hint", ""), rule, raw["wrong"].strip(), raw.get("en", ""))
    raise ValueError(f"unknown exercise kind {raw['kind']!r} in {raw.get('id')!r}")


def _group_key(group: str) -> tuple:
    return (GROUPS.index(group), "") if group in GROUPS else (len(GROUPS), group.lower())


def load(path: Path) -> Explainer:
    """One explainer JSON.  Its language is its folder's name (a ``language``
    field, when given, must agree)."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    rules = data.get("rules") or {}
    folder = path.parent.name
    language = data.get("language", folder)
    if language != folder:
        raise ValueError(f"{path}: language {language!r} but folder {folder!r}")
    level = data.get("level")
    if level not in LEVELS:
        raise ValueError(f"{path}: level must be one of {', '.join(LEVELS)}, not {level!r}")
    if not data.get("group"):
        raise ValueError(f"{path}: a group is needed (e.g. {GROUPS[1]!r})")
    return Explainer(
        slug=data["slug"], title=data["title"], summary=data.get("summary", ""),
        page=path.with_name(data["page"]), instructions=data.get("instructions") or {},
        exercises=tuple(_exercise(e, rules) for e in data["exercises"]),
        language=language, level=level, group=data["group"], order=int(data.get("order", 0)),
    )


def load_dir(root: Path) -> dict[str, Explainer]:
    """Every ``<root>/<language>/*.json``, by slug.  Folders must be language
    codes (``german_pipeline.languages``); slugs are unique across languages
    (they are the page URL and the exercises' ``source``)."""
    from german_pipeline import languages
    out: dict[str, Explainer] = {}
    for path in sorted(Path(root).glob("*/*.json")):
        if path.parent.name not in languages.codes():
            raise ValueError(f"{path}: {path.parent.name!r} is not a language code "
                             f"({', '.join(languages.codes())})")
        ex = load(path)
        if ex.slug in out:
            raise ValueError(f"{path}: slug {ex.slug!r} is used twice")
        out[ex.slug] = ex
    return dict(sorted(out.items(), key=lambda kv: (kv[1].language != "de", kv[1].language,
                                                    kv[1].sort_key)))


@lru_cache(maxsize=1)
def _registry() -> dict[str, Explainer]:
    return load_dir(DIR)


def all_explainers(language: Optional[str] = None) -> list[Explainer]:
    """Every explainer (German first, then by level, group and order), or
    only *language*'s."""
    return [e for e in _registry().values() if language is None or e.language == language]


def get(slug: str) -> Optional[Explainer]:
    return _registry().get(slug)


# ---------------------------------------------------------------------------
# Items ↔ exercises
# ---------------------------------------------------------------------------

def is_exercise_item(item: dict) -> bool:
    return (item.get("source") or "").startswith(SOURCE_PREFIX)


def explainer_for(item: dict) -> Optional[Explainer]:
    if not is_exercise_item(item):
        return None
    return get(item["source"][len(SOURCE_PREFIX):])


def exercise_for(item: dict) -> Optional[Exercise]:
    """The exercise a ``vocab_items`` row stands for (by lemma, else sentence)."""
    exp = explainer_for(item)
    if exp is None:
        return None
    lemma = item.get("lemma")
    if lemma:
        hit = exp.exercise(lemma)
        if hit:
            return hit
    de = (item.get("de") or "").strip()
    return next((e for e in exp.exercises if e.sentence == de), None)


def make_drill(item: dict) -> Optional[tuple[str, str, str, Optional[list[str]], Optional[int]]]:
    """``(drill_type, prompt, gold, choices, correct_idx)`` like
    ``drills.pick_drill_with_pool``, or ``None`` for an ordinary item."""
    ex = exercise_for(item)
    if ex is None:
        return None
    choices = ex.choices
    idx = choices.index(ex.gold) if choices else None
    return ex.drill_type, ex.prompt, ex.gold, choices, idx


def gold_answer(item: dict, drill_type: str) -> Optional[str]:
    ex = exercise_for(item)
    return ex.gold if ex is not None and ex.drill_type == drill_type else None


def instruction_for(item: dict, drill_type: str) -> Optional[str]:
    exp = explainer_for(item)
    return exp.instruction(drill_type) if exp else None


def title_for(item: dict) -> Optional[str]:
    exp = explainer_for(item)
    return exp.title if exp else None


def example_for(item: dict) -> Optional[tuple[str, str]]:
    """``(sentence, translation)`` shown after an answer."""
    ex = exercise_for(item)
    return (ex.sentence, ex.en) if ex else None


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def _match(gold_word: str, user_word: str) -> tuple[bool, str]:
    from german_pipeline import grade
    ok, tags, _ = grade.grade("cloze", gold_word, user_word)
    return ok, tags


def grade_answer(gold: str, user_answer: str) -> tuple[bool, str]:
    """Grade a typed ``grammar_form`` answer against *gold* (``"würde … warten"``).

    The words may come in any order and with any separator; each is graded
    like a cloze word.  Tags: ``typo`` / ``umlaut`` (as in :mod:`grade`) and
    ``word_count`` when the number of words differs (``würde haben`` for
    ``hätte``).
    """
    from german_pipeline.drills import CLOZE_PART_SEP
    from german_pipeline.sep_verbs import _tokens

    parts = [p.strip() for p in gold.split(CLOZE_PART_SEP.strip()) if p.strip()]
    toks = _tokens(user_answer)
    if not toks:
        return False, ""
    if len(toks) != len(parts):
        return False, "word_count"
    umlaut_only = False
    perms = itertools.permutations(toks) if len(toks) <= 4 else [tuple(toks)]
    for perm in perms:
        results = [_match(g, u) for g, u in zip(parts, perm)]
        if all(ok for ok, _ in results):
            tags = sorted({t for _, tg in results for t in tg.split()})
            return True, " ".join(tags)
        if all(ok or "umlaut" in tg.split() for ok, tg in results):
            umlaut_only = True
    return False, "umlaut" if umlaut_only else ""


def feedback_note(item: dict, is_correct: bool, error_tags: str, expected: str) -> Optional[str]:
    """The exercise's rule for a wrong answer, or ``None`` (correct answers
    keep the usual typo/umlaut notes from :func:`grade.feedback_note`)."""
    ex = exercise_for(item)
    if ex is None or is_correct:
        return None
    tags = set((error_tags or "").split())
    lead = ""
    if "umlaut" in tags:
        lead = f"Watch the umlaut: {expected}. "
    elif "word_count" in tags:
        n = len(ex.parts)
        lead = f"{'One word' if n == 1 else f'{n} words'} here: {expected}. "
    return (lead + ex.rule).strip() or None


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def _row(exp: Explainer, ex: Exercise) -> dict:
    return {"de": ex.sentence, "de_mit_artikel": ex.gold, "en": ex.en,
            "notes": f"{exp.title} · {ex.hint}" if ex.hint else exp.title}


def item_ids(con: sqlite3.Connection, exp: Explainer) -> dict[str, int]:
    """``{exercise id: vocab id}`` for the exercises already in the DB."""
    return {lemma: vid for vid, lemma in con.execute(
        "SELECT id, lemma FROM vocab_items WHERE source = ?", (exp.source,))}


def ensure_item(con: sqlite3.Connection, exp: Explainer, ex: Exercise) -> int:
    """The exercise's ``vocab_items`` id, inserting (or refreshing) the row.

    Does not commit: the caller saves the answer in the same transaction
    (``storage.record_attempt`` commits, or rolls back on an error).
    """
    row = _row(exp, ex)
    hit = con.execute("SELECT id, de, de_mit_artikel, en, notes FROM vocab_items "
                      "WHERE source = ? AND lemma = ?", (exp.source, ex.id)).fetchone()
    if hit:
        vid = hit[0]
        if tuple(hit[1:]) != (row["de"], row["de_mit_artikel"], row["en"], row["notes"]):
            con.execute("UPDATE vocab_items SET de = ?, de_mit_artikel = ?, en = ?, notes = ? "
                        "WHERE id = ?", (row["de"], row["de_mit_artikel"], row["en"],
                                         row["notes"], vid))
        return vid
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    cur = con.execute(
        "INSERT INTO vocab_items (de, de_mit_artikel, en, af, notes, word_type, lemma, "
        "created_at, source, enriched_at, language) "
        "VALUES (?, ?, ?, '', ?, 'grammar', ?, ?, ?, ?, ?)",
        (row["de"], row["de_mit_artikel"], row["en"], row["notes"], ex.id, now, exp.source, now,
         exp.language))
    return cur.lastrowid


@dataclass(frozen=True)
class SetEntry:
    exercise: Exercise
    vocab_id: Optional[int]
    box: Optional[int]
    due: bool


def exercise_set(con: sqlite3.Connection, exp: Explainer, *, n: int = SET_SIZE,
                 today: Optional[date] = None) -> list[SetEntry]:
    """The next practice set: due exercises first (lowest box first), then
    never-answered ones in the file's order, then the rest (lowest box,
    earliest due).  Reads only."""
    from german_pipeline import srs
    today = today or srs.today()
    ids = item_ids(con, exp)
    due, new, rest = [], [], []
    for pos, ex in enumerate(exp.exercises):
        vid = ids.get(ex.id)
        state = srs.get_state(con, vid) if vid is not None else None
        if state is None:
            new.append((pos, SetEntry(ex, vid, None, False)))
        elif state.due_date <= today:
            due.append(((state.box, state.due_date, pos), SetEntry(ex, vid, state.box, True)))
        else:
            rest.append(((state.box, state.due_date, pos), SetEntry(ex, vid, state.box, False)))
    ordered = ([e for _, e in sorted(due, key=lambda x: x[0])] + [e for _, e in new]
               + [e for _, e in sorted(rest, key=lambda x: x[0])])
    return ordered[:n]


def progress(con: sqlite3.Connection, exp: Explainer, today: Optional[date] = None) -> dict:
    """``{"exercises", "practised", "known", "due"}`` for the explainer list:
    exercises answered at least once, those at ``srs.KNOWN_BOX`` or above
    (known), and practised ones due for review today."""
    from german_pipeline import srs
    today = today or srs.today()
    ids = list(item_ids(con, exp).values())
    practised = known = due = 0
    for vid in ids:
        state = srs.get_state(con, vid)
        if state is not None:
            practised += 1
            known += state.box >= srs.KNOWN_BOX
            due += state.due_date <= today
    return {"exercises": len(exp.exercises), "practised": practised, "known": known, "due": due}


_COUNTS = ("exercises", "practised", "known", "due")


def hub(con: sqlite3.Connection, language: str = "de",
        today: Optional[date] = None) -> dict:
    """The Grammar hub of *language* (issue #104): every level of
    :data:`LEVELS` (empty ones too), each with its groups of topics and the
    summed progress.  Topics are ``{"explainer": Explainer, **progress}``.
    Reads only."""
    levels = []
    for level in LEVELS:
        topics = [e for e in all_explainers(language) if e.level == level]
        groups: dict[str, list[dict]] = {}
        for e in topics:
            groups.setdefault(e.group, []).append({"explainer": e, **progress(con, e, today)})
        entries = [t for g in groups.values() for t in g]
        levels.append({"level": level, "topics": len(topics),
                       **{k: sum(t[k] for t in entries) for k in _COUNTS},
                       "groups": [{"name": name, "topics": ts} for name, ts in groups.items()]})
    return {"language": language, "topics": sum(lv["topics"] for lv in levels),
            **{k: sum(lv[k] for lv in levels) for k in _COUNTS}, "levels": levels}
