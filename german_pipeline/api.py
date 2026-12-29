"""
german_pipeline.api
~~~~~~~~~~~~~~~~~~~
Small local HTTP API over the practice engine (issue #32).

Endpoints (JSON).  The language (issue #103): ``/queue``, ``/sessions``,
``/grammar``, ``/explainers`` and the Reader and tutor endpoints take the
query parameter ``lang`` (or its older name ``language``), e.g. ``?lang=fr``;
``POST /answers`` takes it in the body.  Without it, German: clients that do
not send it work as before.  The Reader reads German and French (issue
#115), and the tutor chats in both (issue #119).

* ``GET  /health``  — DB path, schema version and the deployed commit
  (``$APP_COMMIT``, set when the Docker image is built).  503 when the DB
  file is missing or cannot be read, so the container health check fails.
* ``GET  /queue``   — today's plan (issue #59): at most the daily goal of
  reviews, most at-risk first, plus new items up to the daily cap, each with
  a ready-to-show drill.  Same plan, order and drill code as the Streamlit
  Practice page (``daily.today_plan`` + ``drills.pick_plan_drill``): a
  warm-up first after a break, then new items mixed in among the reviews
  (issue #63).  ``box: null`` marks a new item (never answered).  When today's
  plan is done, ``plan.done_for_today`` is true and ``items`` is empty;
  verbs with a usable sentence get the separable-verb drill ``sep_verb``
  (issue #38) in place of ``cloze``;
  ``extra=true`` gives optional "keep going" items (ready and weak items,
  ``storage.select_practice_items``).  Answers are not included.
  ``streak`` is the daily practice streak (issue #11, ``streak.get_streak``)
  with a ready-to-show ``message``.  ``xp`` is the total XP, level and XP
  earned today (issue #12, ``xp.get_progress``).  ``goal`` is today's daily
  goal and progress (issue #35, ``goals.status``); the streak block carries
  the streak freezes.  ``lang`` (issues #102, #103; default ``de``) picks
  the language: its plan, daily goal and new-word cap.  The streak and XP are
  shared by all languages.
* ``GET /audio/{vocab_id}?kind=word|sentence`` — the item (with its
  article) or its example sentence read aloud in the item's language (issue
  #105, ``tts.cached_clip``): an MP3 made on first use and kept in
  ``$GERMAN_PIPELINE_AUDIO_DIR`` (default: ``audio/`` next to the DB).
  A new clip is transcribed once in its language and compared with its
  text, with one more try on a mismatch (issue #133); a clip that still
  does not match is kept and logged.  ``$GERMAN_PIPELINE_CHECK_CLIPS=0``
  turns the check off.
* ``POST /answers`` — grade one answer, save it to ``attempts`` and update
  the review schedule (``grade.grade`` + ``storage.record_attempt``).  The
  reply has a feedback ``note`` for typos and umlaut/ß slips
  (``grade.feedback_note``) and an example sentence for the item, plus the
  ``xp`` the answer earned, the new total and level, and ``level_up`` when
  it crossed a level threshold, and ``goal``: progress towards today's goal,
  ``just_met`` when this answer met it and ``freeze_earned`` when that
  earned a streak freeze.
* ``GET  /languages`` — the languages the app teaches (issue #101): name,
  label, on-screen accent keys, greetings and the phone app's wording, from
  ``german_pipeline.languages``.
* ``GET  /sessions/{id}`` — a practice session's accuracy and the change
  since the previous session with at least 3 answers (issue #17,
  ``sessions.delta``), counting the answers in ``lang`` only.  The client
  sends the same ``session_id`` with each answer of a session.
* ``/word-trees/*`` — the Wortbäume app inside the phone app (issue #36,
  ``german_pipeline.word_tree_progress``): ``GET /word-trees/progress``
  (every word-tree verb's box and due day in the app's format),
  ``POST /word-trees/answers`` (a quiz/review answer, saved like any other
  answer), ``POST /word-trees/intro``, ``POST /word-trees/status`` and
  ``POST /word-trees/import`` (one-time merge of browser progress, with
  ``dry_run``).  The app itself is served at ``/app/trees/``.
* ``/explainers/*`` — grammar explainers with exercises (issue #42,
  ``german_pipeline.explainers``): ``GET /explainers`` (title, summary, page
  and progress of each), ``GET /explainers/{slug}/exercises`` (the next
  practice set: due exercises first, then new ones) and
  ``POST /explainers/{slug}/answers`` (an answer by exercise id; the exercise
  becomes a review item the first time it is answered, then comes back in
  ``/queue`` like any other item).  The explainer page itself is
  ``GET /app/explainers/{slug}``.
* ``GET /grammar?lang=de`` — the Grammar hub (issue #104): the
  language's topics (explainers) by level (A1 to B2, empty ones too) and
  group, with progress per topic and per level.
* ``/reader/*`` — Reader v1 (issue #44, ``german_pipeline.reader``):
  ``POST /reader/analyse`` (a pasted text split into tokens and sentences,
  each word marked ``new`` / ``learning`` / ``known`` against the DB; reads
  only), ``POST /reader/lookup`` (a tapped word's meaning: the stored item,
  or one cached LLM call for a word not in the DB) and ``POST /reader/save``
  (adds the word with its sentence as the example, through the Chat Import
  path; duplicates are reported, not re-added).  Texts are not stored.  The
  page is ``/app/reader/``.  ``?lang=fr`` reads French against the French
  items (issue #115); without it, German as before.
* ``/tutor/*`` — AI tutor conversations (issue #45, ``german_pipeline.tutor``):
  ``POST /tutor/start`` (3–6 due or weak words and the tutor's first message),
  ``POST /tutor/turn`` (the learner's message: the tutor's reply, the
  corrections and the target words it used; one LLM call each),
  ``POST /tutor/finish`` (words used, corrections without duplicates; no LLM
  call), ``POST /tutor/save`` (the ticked corrections become contrast cards,
  ``german_pipeline.contrast``) and ``GET /tutor/cards?ids=`` (their drills,
  to practise them straight away; answers go to ``POST /answers``).  The
  conversation lives on the phone and is sent with each turn; the server
  keeps no chat text.  The page is ``/app/tutor/``.
* ``GET  /app/``    — the phone web app (PWA, issue #33): static files from
  ``phone_app/`` (app shell, manifest, service worker).  ``/`` redirects
  there.  All learning logic stays in the engine; the app only shows the
  queue and posts answers.

The API is stateless: the right answer depends only on the item and the
drill type (``drills.gold_answer``), so it is recomputed when an answer is
submitted instead of being sent to the client.

Run::

    uvicorn german_pipeline.api:app --port 8000

and open http://localhost:8000/ (the phone app).

The DB is ``$GERMAN_PIPELINE_DB`` or ``output/german.db`` (relative to the
working directory, like the app and the CLI).  It is migrated with
``storage.init_db`` on startup, as the Practice page does.  The API never
creates a DB: if the file is missing at startup it refuses to start, and if
it disappears later requests get a 503 instead of a new empty DB.

On a Raspberry Pi it runs in Docker (``Dockerfile``, ``compose.yaml``,
issue #68); see ``docs/PI_HOSTING.md``.
"""

from __future__ import annotations

import mimetypes
import os
import random
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from german_pipeline import (contrast, daily, drills, explainers, goals, grade, languages, reader,
                             llm, sep_verbs, sessions, srs, storage, streak, tts, tutor,
                             word_tree_progress, xp)

DEFAULT_DB = Path("output/german.db")
DB_ENV = "GERMAN_PIPELINE_DB"
#: Where clips made by ``GET /audio`` are kept (#105); default ``audio/`` next to the DB.
AUDIO_DIR_ENV = "GERMAN_PIPELINE_AUDIO_DIR"
#: Git commit baked into the Docker image (``GIT_COMMIT`` build arg).
COMMIT_ENV = "APP_COMMIT"

#: The phone web app (issue #33), served at ``/app/``.
PHONE_APP_DIR = Path(__file__).resolve().parents[1] / "phone_app"
#: The Wortbäume app (issue #36), served at ``/app/trees/``.
WORD_TREES_APP_DIR = Path(__file__).resolve().parents[1] / "word_trees"

# Static file types come from the OS on Windows (registry), where ``.js`` can
# be ``text/plain``; browsers refuse to register a service worker served so.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/manifest+json", ".webmanifest")

Mode = Literal["mixed", "translate", "articles", "cloze", "mcq"]
DrillType = Literal["en_to_de", "article", "cloze", "sep_verb", "grammar_form", "grammar_choice",
                    "contrast", "mcq_en_to_de", "mcq_article"]
_MCQ = drills.MCQ_TYPES


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class ReviewInfo(BaseModel):
    box: int
    due_date: str
    label: str = Field(description="e.g. 'Box 2 · next review in 3 days'")


class QueueItem(BaseModel):
    vocab_id: int
    drill_type: DrillType
    prompt: str
    choices: Optional[list[str]] = Field(None, description="Options for MCQ drills; submit the chosen text.")
    due: bool = Field(description="Due for review today (otherwise new or weak).")
    box: Optional[int] = Field(
        None, description="Leitner box. null marks a new item (never answered); "
                          "show it as 'new'.")
    source: Optional[str] = None
    help: Optional[str] = Field(None, description="How to answer this drill (sep_verb, grammar exercises, "
                                                  "contrast cards).")
    topic: Optional[str] = Field(None, description="Explainer title for grammar exercises, e.g. 'Konjunktiv II'; "
                                                   "'More natural' for contrast cards.")


class PlanInfo(BaseModel):
    """Today's plan (issue #59): a doable amount per day, never the backlog."""
    date: str
    goal: int = Field(description="Daily review goal.")
    new_cap: int = Field(description="New items allowed today (0 on a welcome-back day).")
    reviews_done: int
    new_done: int
    reviews_left: int
    new_left: int
    done_today: int
    planned_today: int = Field(description="done_today + remaining.")
    remaining: int
    done_for_today: bool
    waiting: int = Field(description="Ready to review beyond today's plan; spread over the next days.")
    welcome_back: bool = Field(description="First day back after a break; starts with a warm-up.")
    gap_days: Optional[int] = Field(None, description="Days since the last answer before today.")
    warm_up: int = Field(description="Easy items at the start of the queue (welcome back).")


class StreakInfo(BaseModel):
    """Daily practice streak (issue #11): consecutive local days with an answer."""
    current: int = Field(description="Days in a row, ending today (or yesterday if not yet today).")
    longest: int = Field(description="Longest streak ever; kept when a new streak starts.")
    practiced_today: bool
    last_day: Optional[str] = Field(None, description="Most recent practice day (YYYY-MM-DD).")
    fresh_start: bool = Field(description="This streak started after a break.")
    welcome_back: bool = Field(description="Practised before, but the streak no longer runs.")
    freezes: int = Field(description="Streak freezes in store (issue #35).")
    freeze_cap: int = Field(description="Most freezes kept in store.")
    goal_run: int = Field(description="Days in a row the daily goal was met.")
    next_freeze_in: Optional[int] = Field(
        None, description="Goal days still needed for the next freeze; null when the store is full.")
    frozen_days: list[str] = Field(description="Days in the current streak a freeze covered.")
    freeze_earned_today: bool
    message: str = Field(description="One friendly line to show (never about a lost streak).")


class GoalInfo(BaseModel):
    """Today's daily goal (issue #35): the daily_review_goal setting, or the
    whole plan when it is smaller.  Counts items answered today, all sources."""
    date: str
    goal: int
    done: int
    met: bool


class AnswerGoal(BaseModel):
    """The daily goal after this answer (issue #35)."""
    goal: int
    done: int
    met: bool
    just_met: bool = Field(description="This answer met today's goal.")
    freeze_earned: bool = Field(description="Meeting the goal earned a streak freeze.")
    freezes: int = Field(description="Streak freezes in store now.")


class XpInfo(BaseModel):
    """Total XP and level (issue #12)."""
    total: int
    today: int = Field(description="XP earned today (local day).")
    level: int
    level_start: int = Field(description="Total XP at which the current level started.")
    next_level_at: int = Field(description="Total XP at which the next level starts.")
    to_next: int


class AnswerXp(BaseModel):
    """XP for one answer (issue #12): never negative, 0 for a wrong answer."""
    earned: int
    bonus: bool = Field(description="The drill type has a difficulty bonus (cloze, sep_verb, article).")
    total: int
    level: int
    level_up: Optional[int] = Field(None, description="The new level when this answer reached one.")


class Queue(BaseModel):
    date: str
    language: str = Field(description="The language of this plan and goal (issue #102).")
    count: int
    due_count: int
    extra: bool = Field(description="True for 'keep going' items beyond today's plan.")
    plan: PlanInfo
    streak: StreakInfo
    xp: XpInfo
    goal: GoalInfo
    items: list[QueueItem]


class AnswerIn(BaseModel):
    vocab_id: int
    drill_type: DrillType
    prompt: str = Field(min_length=1, max_length=2000, description="The prompt as received from /queue.")
    answer: str = Field(max_length=500, description="Typed answer, or the chosen option for MCQ drills.")
    latency_ms: Optional[int] = Field(None, ge=0)
    session_id: Optional[str] = Field(
        None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
        description="Practice session this answer belongs to (issue #17); the client makes "
                    "one id per session. Answers without one are not compared.")
    lang: Optional[str] = Field(
        None, description="The language being practised (issues #102, #103). The answer counts "
                          "towards its item's language's goal; a different language is refused.")
    language: Optional[str] = Field(None, description="Same as 'lang' (the older name).")


TreeKind = Literal["de-en", "en-de", "cloze"]
_WORD = Field(min_length=1, max_length=80, description="The word-tree verb, e.g. 'aufstehen'.")


class TreeEntry(BaseModel):
    """One verb's progress in the Wortbäume app's format (local day numbers)."""
    box: int
    due: int
    intro: Optional[int] = None
    seen: int = 0
    lapses: int = 0
    last: Optional[int] = None


class TreeProgress(BaseModel):
    today: int = Field(description="Today's local day number (days since 1970-01-01).")
    progress: dict[str, TreeEntry]


class TreeWordIn(BaseModel):
    word: str = _WORD


class TreeAnswerIn(TreeWordIn):
    kind: TreeKind
    correct: bool
    prompt: str = Field(min_length=1, max_length=500)
    answer: str = Field("", max_length=300, description="The chosen option.")
    latency_ms: Optional[int] = Field(None, ge=0)
    session_id: Optional[str] = Field(None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class TreeStatusIn(TreeWordIn):
    status: Literal["known", "learning", "new"]


class TreeStateOut(BaseModel):
    word: str
    state: Optional[TreeEntry] = Field(None, description="null when the verb is back to new.")


class TreeAnswerOut(TreeStateOut):
    xp: int = Field(description="XP this answer earned.")


class TreeImportIn(BaseModel):
    progress: dict[str, dict] = Field(description="{word: {box, due, intro, seen, lapses, last}} "
                                                  "as saved in the browser.")
    dry_run: bool = False


class TreeImportOut(BaseModel):
    added: int
    updated: int
    kept: int
    unknown: list[str]
    invalid: list[str]
    added_words: list[str]
    updated_words: list[str]
    dry_run: bool


class SessionOut(BaseModel):
    """A practice session compared with the previous one (issue #17)."""
    session_id: str
    attempts: int
    correct: int
    accuracy: int = Field(description="Whole percent.")
    comparable: bool = Field(description=f"At least {sessions.MIN_ATTEMPTS} answers; "
                                         "shorter sessions are not compared.")
    previous_accuracy: Optional[int] = None
    previous_attempts: Optional[int] = None
    points: Optional[int] = Field(None, description="Change in percentage points.")
    direction: Optional[Literal["up", "down", "same"]] = None
    label: Optional[str] = Field(None, description="e.g. '▲ +12%  (was 68%)' or '(no prior session)'.")


class LanguageInfo(BaseModel):
    """One language the app teaches (issue #101, ``languages.Profile.public``)."""
    code: str = Field(description="'de', 'fr' (vocab_items.language).")
    name: str = Field(description="English name, e.g. 'German'.")
    native_name: str
    label: str = Field(description="Short label, e.g. 'DE'.")
    accent_keys: list[str] = Field(description="On-screen keys under typed answers.")
    greetings: list[str] = Field(description="Morning (before 11), day (before 18), evening.")
    ui: dict[str, str] = Field(description="The phone app's wording (keys start with 'app_').")


class ExplainerInfo(BaseModel):
    """One grammar explainer (issue #42), a topic of the Grammar hub (#104)."""
    slug: str
    title: str
    summary: str
    url: str = Field(description="The explainer page, e.g. '/app/explainers/konjunktiv-ii'.")
    language: str
    level: str = Field(description="A1, A2, B1 or B2.")
    group: str = Field(description="Hub group within the level, e.g. 'Verbs'.")
    exercises: int
    practised: int = Field(description="Exercises answered at least once (now review items).")
    known: int = Field(description="Practised exercises at the 'known' box or above.")
    due: int = Field(description="Practised exercises due for review today.")


class GrammarGroup(BaseModel):
    name: str
    topics: list[ExplainerInfo]


class GrammarLevel(BaseModel):
    level: str
    topics: int = Field(description="0: the level is still to come.")
    exercises: int
    practised: int
    known: int
    due: int
    groups: list[GrammarGroup]


class GrammarHub(BaseModel):
    """The Grammar hub of one language (issue #104)."""
    language: str
    topics: int
    exercises: int
    practised: int
    known: int
    due: int
    levels: list[GrammarLevel] = Field(description="Every level, A1 to B2, in order.")


class ExerciseItem(BaseModel):
    exercise_id: str
    vocab_id: Optional[int] = Field(None, description="null until the exercise is first answered.")
    drill_type: Literal["grammar_form", "grammar_choice"]
    prompt: str
    choices: Optional[list[str]] = None
    due: bool
    box: Optional[int] = None
    help: Optional[str] = None
    topic: str


class ExerciseSet(BaseModel):
    slug: str
    title: str
    count: int
    goal: GoalInfo
    items: list[ExerciseItem]


class ExerciseAnswerIn(BaseModel):
    exercise_id: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=2000)
    answer: str = Field(max_length=500)
    latency_ms: Optional[int] = Field(None, ge=0)
    session_id: Optional[str] = Field(None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class Example(BaseModel):
    de: str
    en: str = ""


class AnswerOut(BaseModel):
    vocab_id: int
    drill_type: DrillType
    correct: bool
    expected: str
    error_tags: str = Field(description="'' or e.g. 'typo', 'umlaut', 'near_miss', 'article', 'mcq'; "
                                        "for sep_verb also 'word_order', 'prefix', 'prefix_missing', "
                                        "'verb_form'; for grammar_form 'word_count'.")
    note: Optional[str] = Field(None, description="One line on a typo, an umlaut/ß slip or, for sep_verb, "
                                                  "the verb position rule; for a wrong answer to a grammar "
                                                  "exercise, the rule it practises; for a contrast card, "
                                                  "the tutor's explanation (grade.feedback_note).")
    similarity: Optional[float] = None
    example: Optional[Example] = Field(None, description="Example sentence for the item, if any.")
    review: ReviewInfo
    xp: AnswerXp
    goal: AnswerGoal


ReaderStatus = Literal["new", "learning", "known"]


class ReaderTextIn(BaseModel):
    text: str = Field(min_length=1, max_length=reader.MAX_TEXT,
                      description="Pasted text in the language of ``lang`` (German by default).")


class ReaderToken(BaseModel):
    """One piece of the text; joining every ``text`` gives the text back."""
    text: str
    kind: Literal["word", "number", "punct", "space", "break"]
    sentence: int = Field(description="Index into ``sentences``.")
    status: Optional[ReaderStatus] = Field(None, description="Words only.")
    vocab_id: Optional[int] = None
    common: bool = Field(False, description="A very common word, counted as known (not in the DB).")
    group: Optional[int] = Field(None, description="Parts of one split separable verb share a group.")


class ReaderItem(BaseModel):
    vocab_id: int
    de: str
    en: str
    status: ReaderStatus
    box: Optional[int] = None
    label: str = Field(description="e.g. 'Learning · box 1 · next review in 3 days'.")


class ReaderAnalysis(BaseModel):
    sentences: list[str]
    tokens: list[ReaderToken]
    items: list[ReaderItem] = Field(description="The DB items the words were matched to.")


class ReaderWordIn(BaseModel):
    word: str = Field(min_length=1, max_length=reader.MAX_WORD, description="The word as it appears in the text.")
    sentence: str = Field("", max_length=reader.MAX_SENTENCE, description="Its sentence (context and example).")


class ReaderLookupOut(BaseModel):
    word: str
    lemma: str
    de: str = Field(description="Dictionary form, with the article for nouns.")
    en: str
    status: ReaderStatus
    source: Literal["db", "ai"] = Field(description="'db': stored item, no LLM call; 'ai': LLM lookup.")
    in_db: bool
    vocab_id: Optional[int] = None
    word_type: str = ""
    plural: Optional[str] = None
    notes: str = ""
    af: str = ""
    form: str = Field("", description="How the word in the text differs from the lemma, e.g. 'dative plural'.")
    sentence_en: str = ""
    label: str = ""
    common: bool = False


class ReaderSaveOut(BaseModel):
    added: bool
    duplicate: bool = Field(description="Already in the DB: nothing was written.")
    vocab_id: int
    de: str
    en: str
    status: ReaderStatus
    label: str


_TARGET_IDS = Field(min_length=1, max_length=tutor.TARGETS_RANGE[1],
                    description="vocab_ids of the words in play, from /tutor/start.")
_TOPIC = Field("", max_length=tutor.MAX_TOPIC, description="e.g. 'Arbeit'; empty: the tutor chooses.")


class TutorStartIn(BaseModel):
    topic: str = _TOPIC
    n: int = Field(tutor.DEFAULT_TARGETS, ge=tutor.TARGETS_RANGE[0], le=tutor.TARGETS_RANGE[1],
                   description="Words in play.")


class TutorTarget(BaseModel):
    vocab_id: int
    de: str
    en: str
    reason: Literal["due", "weak", "learning"]
    box: Optional[int] = None


class TutorMessage(BaseModel):
    role: Literal["tutor", "learner"]
    text: str = Field(max_length=tutor.MAX_HISTORY_TEXT)


class TutorCorrection(BaseModel):
    wrong: str = Field(min_length=1, max_length=120, description="The learner's words, as written.")
    right: str = Field(min_length=1, max_length=120, description="A more natural way to say them.")
    note: str = Field("", max_length=300, description="Why, in one short English sentence.")
    sentence: str = Field("", max_length=500, description="The corrected sentence (contains `right`), or ''.")
    sentence_en: str = Field("", max_length=500)
    original: str = Field("", max_length=tutor.MAX_MESSAGE, description="The learner's message.")


class TutorStartOut(BaseModel):
    topic: str
    targets: list[TutorTarget]
    reply: str = Field(description="The tutor's first message (in the chat's language).")
    reply_en: str = ""
    max_turns: int = Field(description="Learner messages in a conversation.")
    topics: list[str] = Field(description="Suggested topics.")


class TutorTurnIn(BaseModel):
    targets: list[int] = _TARGET_IDS
    topic: str = _TOPIC
    history: list[TutorMessage] = Field(default_factory=list, max_length=2 * tutor.MAX_TURNS + 1,
                                        description="The conversation so far, oldest first.")
    message: str = Field(min_length=1, max_length=tutor.MAX_MESSAGE, description="The learner's new message.")


class TutorTurnOut(BaseModel):
    reply: str
    reply_en: str = ""
    corrections: list[TutorCorrection] = Field(description="More natural ways to say parts of `message`.")
    used: list[int] = Field(description="Target vocab_ids used in `message`.")
    turn: int = Field(description="Learner messages so far, this one included.")
    turns_left: int
    done: bool = Field(description="The last turn: the tutor said goodbye.")


class TutorFinishIn(BaseModel):
    targets: list[int] = _TARGET_IDS
    history: list[TutorMessage] = Field(default_factory=list, max_length=2 * tutor.MAX_TURNS + 1)
    corrections: list[TutorCorrection] = Field(default_factory=list, max_length=tutor.MAX_CORRECTIONS)


class TutorSummaryCorrection(TutorCorrection):
    saved_id: Optional[int] = Field(None, description="Already a contrast card (vocab_id).")


class TutorFinishOut(BaseModel):
    used: list[int]
    unused: list[int]
    learner_turns: int
    corrections: list[TutorSummaryCorrection]


class TutorSaveIn(BaseModel):
    corrections: list[TutorCorrection] = Field(min_length=1, max_length=tutor.MAX_CORRECTIONS)


class TutorSaved(BaseModel):
    wrong: str
    right: str
    added: bool
    duplicate: bool = Field(description="Already a contrast card: nothing was written.")
    vocab_id: int


class TutorSaveOut(BaseModel):
    added: int
    duplicates: int
    results: list[TutorSaved]


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Build the API for *db_path* (default: ``$GERMAN_PIPELINE_DB`` or
    ``output/german.db``)."""
    path = Path(db_path or os.environ.get(DB_ENV) or DEFAULT_DB)
    audio_dir = Path(os.environ.get(AUDIO_DIR_ENV) or path.parent / "audio")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not path.exists():
            raise RuntimeError(f"Database not found: {path.resolve()} (set {DB_ENV}).")
        con = storage.connect(path)
        try:
            storage.init_db(con)   # review_state + migrations, as Practice does
        finally:
            con.close()
        yield

    app = FastAPI(
        title="German practice API",
        version="1.0",
        description="Today's review queue and answer submission over the shared practice engine.",
        lifespan=lifespan,
    )

    def get_con():
        # sqlite3.connect would create an empty DB in place of a missing one.
        if not path.is_file():
            raise HTTPException(503, "Database not available.")
        try:
            # FastAPI can run setup, the handler and cleanup on different
            # workers. Each request uses its own connection sequentially.
            con = storage.connect(path, check_same_thread=False)
        except sqlite3.Error:      # e.g. no read permission
            raise HTTPException(503, "Database not readable.")
        try:
            yield con
        finally:
            con.close()

    @app.get("/health")
    def health(con: sqlite3.Connection = Depends(get_con)) -> dict:
        try:
            version = storage.schema_version(con)
            con.execute("SELECT 1 FROM vocab_items LIMIT 1").fetchall()
        except sqlite3.Error:
            raise HTTPException(503, "Database not readable.")
        return {"status": "ok", "db": str(path.resolve()), "schema_version": version,
                "commit": os.environ.get(COMMIT_ENV) or None}

    @app.get("/queue", response_model=Queue)
    def queue(
        n: Optional[int] = Query(None, ge=1, le=200,
                                 description="Max drills. Default: all of today's plan; 20 with extra."),
        mode: Mode = Query("mixed", description="Drill types, as in the Practice page."),
        language: str = Depends(language_param),
        extra: bool = Query(False, description="'Keep going': optional items beyond today's plan."),
        source: Optional[str] = Query(None, description="Exact source, e.g. 'word_trees'."),
        source_prefix: Optional[str] = Query(None, description="Source prefix, e.g. 'pipeline:'."),
        seed: Optional[int] = Query(None, description="Seed for a reproducible queue."),
        con: sqlite3.Connection = Depends(get_con),
    ) -> Queue:
        """Today's plan: reviews up to the daily goal (most at-risk first,
        a warm-up first after a break) with new items up to the daily cap
        mixed in among them (one new item after every two reviews).

        All sources by default; narrow with *source* or *source_prefix*.
        """
        if source is not None and source_prefix is not None:
            raise HTTPException(422, "Give at most one of 'source' and 'source_prefix'.")
        plan = daily.today_plan(con, source=source, source_prefix=source_prefix,
                                language=language)
        allowed = drills.MODE_ALLOWED_TYPES[mode]
        rng = random.Random(seed)
        out: list[QueueItem] = []

        def _add(item, pool, drill):
            drill_type, prompt, _gold, choices, _idx = drill
            state = srs.get_state(con, item["id"])
            out.append(QueueItem(
                vocab_id=item["id"], drill_type=drill_type, prompt=prompt,
                choices=choices, due=item["due"], box=state.box if state else None,
                source=item.get("source"), help=_help(item, drill_type),
                topic=_topic(item),
            ))

        if extra:
            limit = n or 20
            fetch_n = limit if allowed is None else limit * 3   # some items fit no drill of the mode
            items = storage.select_practice_items(
                con, fetch_n, source=source, source_prefix=source_prefix,
                default_pipeline_only=False, seed=seed, language=language,
            )
            for item in items:
                drill = drills.pick_drill_with_pool(item, items, rng, allowed)
                if drill is not None:
                    _add(item, items, drill)
                if len(out) == limit:
                    break
        else:
            items = daily.plan_items(con, plan)
            for item in items[:n] if n else items:
                _add(item, items, drills.pick_plan_drill(item, items, rng, allowed))

        return Queue(date=plan.today.isoformat(), language=language, count=len(out),
                     due_count=sum(i.due for i in out), extra=extra,
                     plan=PlanInfo(**plan.as_dict()),
                     streak=StreakInfo(**streak.get_streak(con, today=plan.today).as_dict()),
                     xp=XpInfo(**xp.get_progress(con, today=plan.today).as_dict()),
                     goal=GoalInfo(**goals.status(
                         con, today=plan.today,
                         # The goal covers all sources: reuse the plan only when unfiltered.
                         plan=plan if source is None and source_prefix is None else None,
                         language=language,
                     ).as_dict()),
                     items=out)

    @app.post("/answers", response_model=AnswerOut)
    def answer(body: AnswerIn, con: sqlite3.Connection = Depends(get_con)) -> AnswerOut:
        """Grade an answer, save it to ``attempts`` and update the schedule."""
        item = _load_item(con, body.vocab_id)
        if item is None:
            raise HTTPException(404, f"No vocab item {body.vocab_id}.")
        practising = _resolve_language(body.lang, body.language, default=None)
        if practising is not None and practising != item["language"]:
            raise HTTPException(422, f"Item {body.vocab_id} is in '{item['language']}', "
                                     f"not '{practising}'.")
        return _grade_and_save(con, item, body.drill_type, body.prompt, body.answer,
                               body.latency_ms, body.session_id)

    @app.get("/sessions/{session_id}", response_model=SessionOut)
    def session(session_id: str, language: str = Depends(language_param),
                con: sqlite3.Connection = Depends(get_con)) -> SessionOut:
        """A session's accuracy and the change since the previous session in
        the same language (issue #103)."""
        stats = sessions.session_stats(con, session_id, language=language)
        if stats is None:
            raise HTTPException(404, "No answers in this session.")
        d = sessions.delta(con, session_id, language=language)
        if d is None:
            return SessionOut(session_id=session_id, attempts=stats.attempts,
                              correct=stats.correct, accuracy=stats.pct, comparable=False)
        return SessionOut(comparable=True, **d.as_dict())

    # ── Grammar explainers (issue #42) ────────────────────────────────────
    def _explainer(slug: str) -> explainers.Explainer:
        exp = explainers.get(slug)
        if exp is None:
            raise HTTPException(404, f"No explainer '{slug}'.")
        return exp

    @app.get("/audio/{vocab_id}", response_class=FileResponse,
             responses={200: {"content": {"audio/mpeg": {}}}})
    def audio(vocab_id: int,
              kind: Literal["word", "sentence"] = Query("word", description="The item or its example."),
              con: sqlite3.Connection = Depends(get_con)) -> FileResponse:
        """The item (with its article) or its example sentence read aloud in
        the item's language (issue #105).  Made once (and checked, #133),
        then served from disk."""
        item = _load_item(con, vocab_id)
        if item is None:
            raise HTTPException(404, f"No vocab item {vocab_id}.")
        if kind == "word":
            text = (item.get("de_mit_artikel") or item.get("de") or "").strip()
        else:
            ex = storage.fetch_example(con, vocab_id)
            text = (ex or {}).get("de") or ""
        if not text:
            raise HTTPException(404, f"Item {vocab_id} has no {kind} to read.")
        try:
            clip = tts.cached_clip(text, kind, item.get("language") or languages.DEFAULT, audio_dir,
                                   check=tts.openai_check_clip if tts.clip_check_enabled() else None)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except llm.LLMError as exc:
            raise HTTPException(503, f"Speech is not available right now: {exc}")
        # Content-addressed by the text; no-cache so a corrected item is re-checked.
        return FileResponse(clip, media_type="audio/mpeg", headers={"Cache-Control": "no-cache"})

    @app.get("/languages", response_model=list[LanguageInfo])
    def language_list() -> list[LanguageInfo]:
        """Every language the app teaches, German first.  Reads no DB."""
        return [LanguageInfo(**p.public()) for p in languages.all_profiles()]

    @app.get("/explainers", response_model=list[ExplainerInfo])
    def explainer_list(
        language: Optional[str] = Depends(optional_language_param),
        con: sqlite3.Connection = Depends(get_con),
    ) -> list[ExplainerInfo]:
        """Every explainer with its progress (German first, by level and group);
        with ``lang``, only that language's."""
        return [_explainer_info(e, explainers.progress(con, e))
                for e in explainers.all_explainers(language)]

    @app.get("/grammar", response_model=GrammarHub)
    def grammar_hub(
        language: str = Depends(language_param),
        con: sqlite3.Connection = Depends(get_con),
    ) -> GrammarHub:
        """The Grammar hub (issue #104): topics by level and group, with progress."""
        h = explainers.hub(con, language)
        levels = [GrammarLevel(**{k: v for k, v in lv.items() if k != "groups"}, groups=[
            GrammarGroup(name=g["name"], topics=[
                _explainer_info(t["explainer"], {k: t[k] for k in ("exercises", "practised",
                                                                    "known", "due")})
                for t in g["topics"]])
            for g in lv["groups"]]) for lv in h["levels"]]
        return GrammarHub(**{k: v for k, v in h.items() if k != "levels"}, levels=levels)

    @app.get("/explainers/{slug}/exercises", response_model=ExerciseSet)
    def explainer_exercises(
        slug: str,
        n: int = Query(explainers.SET_SIZE, ge=1, le=50, description="Exercises in the set."),
        con: sqlite3.Connection = Depends(get_con),
    ) -> ExerciseSet:
        """The next practice set: due exercises first, then new ones, then the rest.
        Reads only; an exercise is saved when it is answered."""
        exp = _explainer(slug)
        today = srs.today()
        items = [ExerciseItem(
            exercise_id=e.exercise.id, vocab_id=e.vocab_id, drill_type=e.exercise.drill_type,
            prompt=e.exercise.prompt, choices=e.exercise.choices, due=e.due, box=e.box,
            help=exp.instruction(e.exercise.drill_type), topic=exp.title,
        ) for e in explainers.exercise_set(con, exp, n=n, today=today)]
        return ExerciseSet(slug=exp.slug, title=exp.title, count=len(items),
                           goal=GoalInfo(**goals.status(con, today=today,
                                                        language=exp.language).as_dict()),
                           items=items)

    @app.post("/explainers/{slug}/answers", response_model=AnswerOut)
    def explainer_answer(slug: str, body: ExerciseAnswerIn,
                         con: sqlite3.Connection = Depends(get_con)) -> AnswerOut:
        """Grade and save an answer to an exercise; the exercise becomes a
        review item (``vocab_items`` row) the first time."""
        exp = _explainer(slug)
        ex = exp.exercise(body.exercise_id)
        if ex is None:
            raise HTTPException(404, f"No exercise '{body.exercise_id}' in '{slug}'.")
        vid = explainers.ensure_item(con, exp, ex)        # committed with the answer
        item = _load_item(con, vid)
        return _grade_and_save(con, item, ex.drill_type, body.prompt, body.answer,
                               body.latency_ms, body.session_id)

    # ── Word trees in the phone app (issue #36) ───────────────────────────
    def _tree_verb(con: sqlite3.Connection, word: str) -> int:
        vid = word_tree_progress.vocab_id(con, word)
        if vid is None:
            raise HTTPException(404, f"'{word}' is not a word-tree verb in the database.")
        return vid

    @app.get("/word-trees/progress", response_model=TreeProgress)
    def tree_progress(con: sqlite3.Connection = Depends(get_con)) -> TreeProgress:
        """Every word-tree verb's box and due day, in the app's format."""
        return TreeProgress(today=word_tree_progress.day_number(srs.today()),
                            progress=word_tree_progress.progress(con))

    @app.post("/word-trees/answers", response_model=TreeAnswerOut)
    def tree_answer(body: TreeAnswerIn, con: sqlite3.Connection = Depends(get_con)) -> TreeAnswerOut:
        """Save a word-tree quiz/review answer (graded in the app: multiple choice)."""
        vid = _tree_verb(con, body.word)
        state = word_tree_progress.record(
            con, vid, kind=body.kind, correct=body.correct, prompt=body.prompt,
            answer=body.answer, latency_ms=body.latency_ms, session_id=body.session_id)
        earned = xp.attempt_xp(word_tree_progress.DRILL_TYPES[body.kind], body.correct, "")
        return TreeAnswerOut(word=body.word, state=word_tree_progress.to_browser(state), xp=earned)

    @app.post("/word-trees/intro", response_model=TreeStateOut)
    def tree_intro(body: TreeWordIn, con: sqlite3.Connection = Depends(get_con)) -> TreeStateOut:
        """A new verb's intro card was shown: it starts in box 0, due today."""
        state = word_tree_progress.introduce(con, _tree_verb(con, body.word))
        return TreeStateOut(word=body.word, state=word_tree_progress.to_browser(state))

    @app.post("/word-trees/status", response_model=TreeStateOut)
    def tree_status(body: TreeStatusIn, con: sqlite3.Connection = Depends(get_con)) -> TreeStateOut:
        """'I know this' (box 3+), 'Still learning' (box 0) or back to new."""
        state = word_tree_progress.set_status(con, _tree_verb(con, body.word), body.status)
        return TreeStateOut(word=body.word,
                            state=word_tree_progress.to_browser(state) if state else None)

    @app.post("/word-trees/import", response_model=TreeImportOut)
    def tree_import(body: TreeImportIn, con: sqlite3.Connection = Depends(get_con)) -> TreeImportOut:
        """Merge progress saved in a browser once (the more recent review wins).
        ``dry_run`` shows what would change without writing."""
        report = word_tree_progress.import_progress(con, body.progress, dry_run=body.dry_run)
        return TreeImportOut(**report.as_dict())

    # ── Reader (issue #44) ────────────────────────────────────────────────
    def _lookup_failed(exc: reader.LookupFailed) -> HTTPException:
        return HTTPException(503 if exc.kind == "config" else 502, str(exc))

    @app.post("/reader/analyse", response_model=ReaderAnalysis, response_model_exclude_defaults=True)
    def reader_analyse(body: ReaderTextIn, con: sqlite3.Connection = Depends(get_con),
                       language: str = Depends(language_param)) -> ReaderAnalysis:
        """Split a text into words and mark each against the DB items in its
        language (``lang``; French: issue #115).  Reads only; the text is not
        stored."""
        a = reader.analyse(con, body.text, language=language)
        return ReaderAnalysis(
            sentences=a.sentences,
            tokens=[ReaderToken(text=t.text, kind=t.kind, sentence=t.sentence, status=t.status,
                                vocab_id=t.vocab_id, common=t.common, group=t.group) for t in a.tokens],
            items=[ReaderItem(**it) for it in a.items.values()],
        )

    @app.post("/reader/lookup", response_model=ReaderLookupOut)
    def reader_lookup(body: ReaderWordIn, con: sqlite3.Connection = Depends(get_con),
                      language: str = Depends(language_param)) -> ReaderLookupOut:
        """A tapped word's meaning: the stored item when the word is in the DB,
        otherwise one LLM call (cached per language, word and sentence)."""
        try:
            found = reader.lookup(con, body.word, body.sentence, language=language)
        except reader.LookupFailed as exc:
            raise _lookup_failed(exc)
        return ReaderLookupOut(**found.as_dict())

    @app.post("/reader/save", response_model=ReaderSaveOut)
    def reader_save(body: ReaderWordIn, con: sqlite3.Connection = Depends(get_con),
                    language: str = Depends(language_param)) -> ReaderSaveOut:
        """Save a tapped word with its sentence as the example (a new item in
        that language's daily plan).  A word already in the DB is reported,
        not re-added."""
        try:
            saved = reader.save(con, body.word, body.sentence, language=language)
        except reader.LookupFailed as exc:
            raise _lookup_failed(exc)
        return ReaderSaveOut(**saved.as_dict())

    # ── AI tutor (issue #45) ──────────────────────────────────────────────
    def _tutor_failed(exc: tutor.TutorFailed) -> HTTPException:
        return HTTPException(503 if exc.kind == "config" else 502, str(exc))

    def _targets(con: sqlite3.Connection, ids: list[int], language: str) -> list[tutor.Target]:
        targets = tutor.load_targets(con, ids, language)
        if not targets:
            raise HTTPException(422, "None of these words can be used in a conversation.")
        return targets

    def _history(msgs: list[TutorMessage]) -> list[tutor.Message]:
        return [tutor.Message(m.role, m.text) for m in msgs]

    def _corrections(cs: list[TutorCorrection]) -> list[tutor.Correction]:
        return [tutor.Correction(**c.model_dump()) for c in cs]

    def _level(con: sqlite3.Connection, language: str) -> Optional[str]:
        # German keeps its own prompt (no level in it).
        return None if language == tutor.LANGUAGE else tutor.learner_level(con, language)

    @app.post("/tutor/start", response_model=TutorStartOut)
    def tutor_start(body: TutorStartIn, con: sqlite3.Connection = Depends(get_con),
                    language: str = Depends(language_param)) -> TutorStartOut:
        """Pick the words in play (due and weak first, in the chat's language)
        and get the tutor's first message (one LLM call).  Reads only."""
        targets = tutor.pick_targets(con, body.n, language=language)
        if not targets:
            raise HTTPException(409, "No words to practise yet: add or practise some words first.")
        try:
            first = tutor.opening(targets, body.topic, language=language, level=_level(con, language))
        except tutor.TutorFailed as exc:
            raise _tutor_failed(exc)
        return TutorStartOut(topic=body.topic.strip(), targets=[TutorTarget(**t.as_dict()) for t in targets],
                             reply=first.reply, reply_en=first.reply_en, max_turns=tutor.MAX_TURNS,
                             topics=list(tutor.topics(language)))

    @app.post("/tutor/turn", response_model=TutorTurnOut)
    def tutor_turn(body: TutorTurnIn, con: sqlite3.Connection = Depends(get_con),
                   language: str = Depends(language_param)) -> TutorTurnOut:
        """The tutor's reply to the learner's message, with corrections and the
        target words used (one LLM call).  Reads only."""
        targets = _targets(con, body.targets, language)
        try:
            res = tutor.take_turn(con, targets, body.topic, _history(body.history), body.message,
                                  language=language, level=_level(con, language))
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        except tutor.TutorFailed as exc:
            raise _tutor_failed(exc)
        return TutorTurnOut(**res.as_dict())

    @app.post("/tutor/finish", response_model=TutorFinishOut)
    def tutor_finish(body: TutorFinishIn, con: sqlite3.Connection = Depends(get_con),
                     language: str = Depends(language_param)) -> TutorFinishOut:
        """Words used over the whole conversation and the corrections without
        duplicates, each marked when it is already saved.  No LLM call; reads only."""
        s = tutor.summarize(con, _targets(con, body.targets, language), _history(body.history),
                            _corrections(body.corrections), language)
        return TutorFinishOut(**s.as_dict())

    @app.post("/tutor/save", response_model=TutorSaveOut)
    def tutor_save(body: TutorSaveIn, con: sqlite3.Connection = Depends(get_con),
                   language: str = Depends(language_param)) -> TutorSaveOut:
        """Save the ticked corrections as contrast cards of the chat's language
        (new items in its daily plan).  Corrections already saved are
        reported, not re-added."""
        results = tutor.save(con, _corrections(body.corrections), language)
        return TutorSaveOut(added=sum(r.added for r in results), duplicates=sum(r.duplicate for r in results),
                            results=[TutorSaved(**r.as_dict()) for r in results])

    @app.get("/tutor/cards", response_model=list[QueueItem])
    def tutor_cards(ids: str = Query(..., pattern=r"^\d+(,\d+){0,29}$",
                                     description="Comma-separated vocab_ids from /tutor/save."),
                    con: sqlite3.Connection = Depends(get_con),
                    language: str = Depends(language_param)) -> list[QueueItem]:
        """The contrast-card drills for these items, to practise them now.
        Items that are not contrast cards of the language are left out.  Reads only."""
        out = []
        for vid in dict.fromkeys(int(i) for i in ids.split(",")):
            item = _load_item(con, vid)
            if item and (item.get("language") or languages.DEFAULT) != language:
                item = None
            drill = contrast.make_drill(item) if item else None
            if drill is None:
                continue
            state = srs.get_state(con, vid)
            out.append(QueueItem(vocab_id=vid, drill_type=drill[0], prompt=drill[1], due=False,
                                 box=state.box if state else None, source=item.get("source"),
                                 help=contrast.INSTRUCTION, topic=_topic(item)))
        return out

    # The explainer pages (issue #42) live with their exercises in
    # german_pipeline/explainers/ (the Streamlit page embeds the same files).
    @app.get("/app/explainers/{slug}", include_in_schema=False)
    def explainer_page(slug: str) -> HTMLResponse:
        exp = _explainer(slug)
        return HTMLResponse(exp.page.read_text(encoding="utf-8"))

    if PHONE_APP_DIR.is_dir():
        @app.get("/", include_in_schema=False)
        def root() -> RedirectResponse:
            return RedirectResponse("/app/")

        # The Wortbäume app inside the phone app (#36); mounted before /app.
        if WORD_TREES_APP_DIR.is_dir():
            app.mount("/app/trees", StaticFiles(directory=WORD_TREES_APP_DIR, html=True),
                      name="word_trees")
        app.mount("/app", StaticFiles(directory=PHONE_APP_DIR, html=True), name="phone_app")

    return app


def _grade_and_save(con: sqlite3.Connection, item: dict, drill_type: str, prompt: str,
                    answer: str, latency_ms: Optional[int], session_id: Optional[str]) -> AnswerOut:
    """Grade *answer*, save it (``storage.record_attempt``: attempt, schedule,
    XP, goal in one commit) and build the reply.  Shared by ``/answers`` and
    the explainer exercises."""
    vocab_id = item["id"]
    gold = drills.gold_answer(item, drill_type)
    if gold is None:
        con.rollback()                       # e.g. a row just inserted by ensure_item
        raise HTTPException(422, f"Drill type '{drill_type}' does not apply to item {vocab_id}.")

    user_answer = answer.strip()
    if drill_type in _MCQ:
        # Same grading as the Practice page: the chosen option must be the right one.
        correct = user_answer == gold
        tags = "" if correct else ("mcq article" if drill_type == "mcq_article" else "mcq")
        similarity = None
    else:
        correct, tags, similarity = grade.grade(drill_type, gold, user_answer,
                                                item.get("language"))

    today = srs.today()
    language = item.get("language") or languages.DEFAULT    # the goal of the item's language (#102)
    goal_met_before = goals.met_on(con, today, language)
    state = storage.record_attempt(
        con, vocab_id=vocab_id, drill_type=drill_type, prompt=prompt,
        user_answer=user_answer, is_correct=correct, error_tags=tags,
        latency_ms=latency_ms, on=today, session_id=session_id,
    )
    earned = xp.attempt_xp(drill_type, correct, tags)
    total = xp.total_xp(con)
    goal = goals.status(con, today=today, language=language)
    just_met = not goal_met_before and goals.met_on(con, today, language)
    st = streak.get_streak(con, today=today)
    return AnswerOut(
        vocab_id=vocab_id, drill_type=drill_type, correct=correct,
        expected=gold, error_tags=tags, similarity=similarity,
        note=grade.feedback_note(correct, tags, gold, item=item),
        example=_example(con, item, drill_type),
        review=ReviewInfo(box=state.box, due_date=state.due_date.isoformat(),
                          label=srs.next_review_label(state.box, state.due_date)),
        xp=AnswerXp(earned=earned, bonus=xp.has_bonus(drill_type), total=total,
                    level=xp.level_for(total), level_up=xp.level_up(total - earned, total)),
        goal=AnswerGoal(goal=goal.goal, done=goal.done, met=goal.met, just_met=just_met,
                        freeze_earned=just_met and st.freeze_earned_today,
                        freezes=st.freezes),
    )


def _help(item: dict, drill_type: str) -> Optional[str]:
    if drill_type == "sep_verb":
        return sep_verbs.INSTRUCTION
    if drill_type == contrast.DRILL_TYPE:
        return contrast.INSTRUCTION
    return explainers.instruction_for(item, drill_type)


def _topic(item: dict) -> Optional[str]:
    """Tag shown on the card: the explainer's title, or 'More natural' for
    a contrast card."""
    if contrast.is_contrast_item(item):
        return "More natural"
    return explainers.title_for(item)


def _explainer_info(e: "explainers.Explainer", progress: dict) -> ExplainerInfo:
    return ExplainerInfo(slug=e.slug, title=e.title, summary=e.summary,
                         url=f"/app/explainers/{e.slug}", language=e.language, level=e.level,
                         group=e.group, **progress)


def _check_language(language: str) -> None:
    if language not in languages.codes():
        raise HTTPException(422, f"Unknown language '{language}'; "
                                 f"known: {', '.join(languages.codes())}.")


def _resolve_language(lang: Optional[str], language: Optional[str], *,
                      default: Optional[str] = languages.DEFAULT) -> Optional[str]:
    """The language a request asks for (issue #103): ``lang``, or the older
    name ``language``; *default* when neither is given.  An unknown code, or
    the two names disagreeing, is a 422."""
    if lang is not None and language is not None and lang != language:
        raise HTTPException(422, f"'lang' ({lang}) and 'language' ({language}) disagree; give one.")
    code = lang if lang is not None else language
    if code is None:
        return default
    _check_language(code)
    return code


_LANG_HELP = "Language code, e.g. 'de' or 'fr' (issue #103). Without it: German."
_LANGUAGE_HELP = "Same as 'lang' (the older name)."


def language_param(lang: Optional[str] = Query(None, description=_LANG_HELP),
                   language: Optional[str] = Query(None, description=_LANGUAGE_HELP)) -> str:
    """Query parameters ``lang`` / ``language``; German when neither is given."""
    return _resolve_language(lang, language)


def optional_language_param(
        lang: Optional[str] = Query(None, description="Only this language (issue #103)."),
        language: Optional[str] = Query(None, description=_LANGUAGE_HELP)) -> Optional[str]:
    """As :func:`language_param`, but ``None`` (every language) when neither is given."""
    return _resolve_language(lang, language, default=None)


def _load_item(con: sqlite3.Connection, vocab_id: int) -> Optional[dict]:
    rows = storage.fetch_vocab_by_ids(con, [vocab_id])
    if not rows:
        return None
    item = rows[0]
    item["examples"] = storage.fetch_cloze_examples(con, [vocab_id]).get(vocab_id, [])
    return item


def _example(con: sqlite3.Connection, item: dict, drill_type: str) -> Optional[Example]:
    """The sentence a separable-verb drill was built from, else a stored
    example sentence, else the item itself when it is a sentence a cloze
    drill was built from."""
    if drill_type == "sep_verb":
        f = sep_verbs.frame(item)
        if f:
            return Example(de=f.sentence, en=f.en_sentence)
    if drill_type in explainers.DRILL_TYPES:
        # A choice already shows the whole sentence as the expected answer.
        made = explainers.example_for(item) if drill_type == explainers.FORM else None
        return Example(de=made[0], en=made[1]) if made else None
    ex = storage.fetch_example(con, item["id"])
    if ex:
        return Example(**ex)
    de = (item.get("de") or "").strip()
    if drill_type == "cloze" and " " in de:
        return Example(de=de, en=(item.get("en") or "").strip())
    return None


#: ``uvicorn german_pipeline.api:app`` — the DB is opened on startup, not on import.
app = create_app()
