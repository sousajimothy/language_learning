"""
german_pipeline.api
~~~~~~~~~~~~~~~~~~~
Small local HTTP API over the practice engine (issue #32).

Endpoints (JSON):

* ``GET  /health``  — DB path and schema version.
* ``GET  /queue``   — today's practice queue: due items first, then new and
  weak ones, each with a ready-to-show drill (same selection and drill code
  as the Streamlit Practice page: ``storage.select_practice_items`` +
  ``drills.pick_drill_with_pool``).  Answers are not included.
* ``POST /answers`` — grade one answer, save it to ``attempts`` and update
  the review schedule (``grade.grade`` + ``storage.record_attempt``).

The API is stateless: the right answer depends only on the item and the
drill type (``drills.gold_answer``), so it is recomputed when an answer is
submitted instead of being sent to the client.

Run::

    uvicorn german_pipeline.api:app --port 8000

The DB is ``$GERMAN_PIPELINE_DB`` or ``output/german.db`` (relative to the
working directory, like the app and the CLI).  It is migrated with
``storage.init_db`` on startup, as the Practice page does.
"""

from __future__ import annotations

import os
import random
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from german_pipeline import drills, grade, srs, storage

DEFAULT_DB = Path("output/german.db")
DB_ENV = "GERMAN_PIPELINE_DB"

Mode = Literal["mixed", "translate", "articles", "cloze", "mcq"]
DrillType = Literal["en_to_de", "article", "cloze", "mcq_en_to_de", "mcq_article"]
_MCQ = {"mcq_en_to_de", "mcq_article"}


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
    box: Optional[int] = Field(None, description="Leitner box; null for a new item.")
    source: Optional[str] = None


class Queue(BaseModel):
    date: str
    count: int
    due_count: int
    items: list[QueueItem]


class AnswerIn(BaseModel):
    vocab_id: int
    drill_type: DrillType
    prompt: str = Field(min_length=1, max_length=2000, description="The prompt as received from /queue.")
    answer: str = Field(max_length=500, description="Typed answer, or the chosen option for MCQ drills.")
    latency_ms: Optional[int] = Field(None, ge=0)


class AnswerOut(BaseModel):
    vocab_id: int
    drill_type: DrillType
    correct: bool
    expected: str
    error_tags: str
    similarity: Optional[float] = None
    review: ReviewInfo


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Build the API for *db_path* (default: ``$GERMAN_PIPELINE_DB`` or
    ``output/german.db``)."""
    path = Path(db_path or os.environ.get(DB_ENV) or DEFAULT_DB)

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
        con = storage.connect(path)
        try:
            yield con
        finally:
            con.close()

    @app.get("/health")
    def health(con: sqlite3.Connection = Depends(get_con)) -> dict:
        return {"status": "ok", "db": str(path.resolve()),
                "schema_version": storage.schema_version(con)}

    @app.get("/queue", response_model=Queue)
    def queue(
        n: int = Query(20, ge=1, le=200, description="Number of drills."),
        mode: Mode = Query("mixed", description="Drill types, as in the Practice page."),
        source: Optional[str] = Query(None, description="Exact source, e.g. 'word_trees'."),
        source_prefix: Optional[str] = Query(None, description="Source prefix, e.g. 'pipeline:'."),
        seed: Optional[int] = Query(None, description="Seed for a reproducible queue."),
        con: sqlite3.Connection = Depends(get_con),
    ) -> Queue:
        """Due items first (most overdue first), then new and weak items.

        All sources by default; narrow with *source* or *source_prefix*.
        """
        if source is not None and source_prefix is not None:
            raise HTTPException(422, "Give at most one of 'source' and 'source_prefix'.")
        allowed = drills.MODE_ALLOWED_TYPES[mode]
        fetch_n = n if allowed is None else n * 3   # some items fit no drill of the mode
        items = storage.select_practice_items(
            con, fetch_n, source=source, source_prefix=source_prefix,
            default_pipeline_only=False, seed=seed,
        )
        rng = random.Random(seed)
        out: list[QueueItem] = []
        for item in items:
            drill = drills.pick_drill_with_pool(item, items, rng, allowed)
            if drill is None:
                continue
            drill_type, prompt, _gold, choices, _idx = drill
            state = srs.get_state(con, item["id"])
            out.append(QueueItem(
                vocab_id=item["id"], drill_type=drill_type, prompt=prompt,
                choices=choices, due=item["due"], box=state.box if state else None,
                source=item.get("source"),
            ))
            if len(out) == n:
                break
        return Queue(date=srs.today().isoformat(), count=len(out),
                     due_count=sum(i.due for i in out), items=out)

    @app.post("/answers", response_model=AnswerOut)
    def answer(body: AnswerIn, con: sqlite3.Connection = Depends(get_con)) -> AnswerOut:
        """Grade an answer, save it to ``attempts`` and update the schedule."""
        item = _load_item(con, body.vocab_id)
        if item is None:
            raise HTTPException(404, f"No vocab item {body.vocab_id}.")
        gold = drills.gold_answer(item, body.drill_type)
        if gold is None:
            raise HTTPException(422, f"Drill type '{body.drill_type}' does not apply to item {body.vocab_id}.")

        user_answer = body.answer.strip()
        if body.drill_type in _MCQ:
            # Same grading as the Practice page: the chosen option must be the right one.
            correct = user_answer == gold
            tags = "" if correct else ("mcq article" if body.drill_type == "mcq_article" else "mcq")
            similarity = None
        else:
            correct, tags, similarity = grade.grade(body.drill_type, gold, user_answer)

        state = storage.record_attempt(
            con, vocab_id=body.vocab_id, drill_type=body.drill_type, prompt=body.prompt,
            user_answer=user_answer, is_correct=correct, error_tags=tags,
            latency_ms=body.latency_ms,
        )
        return AnswerOut(
            vocab_id=body.vocab_id, drill_type=body.drill_type, correct=correct,
            expected=gold, error_tags=tags, similarity=similarity,
            review=ReviewInfo(box=state.box, due_date=state.due_date.isoformat(),
                              label=srs.next_review_label(state.box, state.due_date)),
        )

    return app


def _load_item(con: sqlite3.Connection, vocab_id: int) -> Optional[dict]:
    rows = storage.fetch_vocab_by_ids(con, [vocab_id])
    if not rows:
        return None
    item = rows[0]
    item["examples"] = storage.fetch_cloze_examples(con, [vocab_id]).get(vocab_id, [])
    return item


#: ``uvicorn german_pipeline.api:app`` — the DB is opened on startup, not on import.
app = create_app()
