"""
german_pipeline.daily
~~~~~~~~~~~~~~~~~~~~~
Today's plan: a doable amount of practice per day (issue #59).

The Leitner schedule (:mod:`german_pipeline.srs`) says *what* is ready to
review.  After a break that can be every scheduled item at once.  This module
decides how much of it to show **today**, so coming back never means facing
the whole backlog:

* **Daily goal** — at most ``goal`` reviews (default 20) and ``new_per_day``
  new items (default 10, same as ``newPerDay`` in ``word_trees/app.js``) per
  local day.  Answers already given today count towards it, from any page or
  the API.  Finishing both means *done for today*; anything more is optional
  ("keep going").
* **Most at-risk first** — reviews are ordered by lowest box, then by how
  late they are relative to their box interval.  Items already answered today
  are not planned again (a wrong answer puts an item back in box 0, due today;
  it is practised again tomorrow or via "keep going").
* **New items mixed in** — after the warm-up (if any), new items are
  interleaved with the reviews: one new item after every
  ``REVIEWS_PER_NEW`` reviews while both remain (issue #63).  Practice, the
  API and the CLI all practise in :attr:`TodayPlan.item_ids` order.
* **Welcome back** — after a gap of ``WELCOME_BACK_GAP_DAYS`` or more since
  the last answer, today's plan starts with a short warm-up of the easiest
  ready items (highest box, then best accuracy) and brings no new items.
* **Smoothing is display-only** — stored ``due_date`` values are never
  changed.  The 7-day forecast projects the load if the goal is done each
  day: each day shows ``min(goal, waiting + falling due)``.

The daily goal and new-item cap live in the ``settings`` table
(:func:`get_settings` / :func:`set_settings`).  Home, Practice, Stats, the
API and CLI ``practice`` all read today's plan through :func:`today_plan`, so
their numbers match.

Languages (issue #102)
----------------------
Each language has its own plan, daily goal and new-item cap.  German keeps
the original keys (``daily_review_goal``, ``new_per_day``), so its values
carry over; another language stores ``daily_review_goal:fr`` and
``new_per_day:fr`` and starts from the defaults.  Welcome back looks at the
gap since the last answer *in that language*: coming back to French after a
week of German starts French gently.  The streak and XP are shared
(:mod:`streak`, :mod:`xp`).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from german_pipeline import srs, storage

DEFAULT_GOAL: int = 20
DEFAULT_NEW_PER_DAY: int = 10
GOAL_RANGE: tuple[int, int] = (5, 200)
NEW_PER_DAY_RANGE: tuple[int, int] = (0, 50)
#: Days without any answer after which today's plan becomes a gentle restart.
WELCOME_BACK_GAP_DAYS: int = 4
#: Number of easy items that open a welcome-back session.
WARM_UP_SIZE: int = 5
#: Reviews between two new items in today's plan (issue #63).
REVIEWS_PER_NEW: int = 2

_KEY_GOAL = "daily_review_goal"
_KEY_NEW = "new_per_day"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    goal: int = DEFAULT_GOAL
    new_per_day: int = DEFAULT_NEW_PER_DAY


def _clamp(value: int, bounds: tuple[int, int]) -> int:
    lo, hi = bounds
    return max(lo, min(hi, int(value)))


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def setting_keys(language: Optional[str] = None) -> tuple[str, str]:
    """``settings`` keys of *language*'s daily goal and new-item cap.

    German (and ``None``) keeps the keys from before #102; another language
    adds ``:<code>`` (``daily_review_goal:fr``).
    """
    language = language or storage.DEFAULT_LANGUAGE
    if language == storage.DEFAULT_LANGUAGE:
        return _KEY_GOAL, _KEY_NEW
    return f"{_KEY_GOAL}:{language}", f"{_KEY_NEW}:{language}"


def get_settings(con: sqlite3.Connection, language: Optional[str] = None) -> Settings:
    """Daily goal and new-item cap of *language* (default German; defaults
    when unset or no table yet)."""
    if not _has_table(con, "settings"):
        return Settings()
    key_goal, key_new = setting_keys(language)
    rows = dict(con.execute(
        "SELECT key, value FROM settings WHERE key IN (?, ?)", (key_goal, key_new)
    ).fetchall())

    def _int(key: str, default: int, bounds: tuple[int, int]) -> int:
        try:
            return _clamp(int(rows[key]), bounds)
        except (KeyError, TypeError, ValueError):
            return default

    return Settings(
        goal=_int(key_goal, DEFAULT_GOAL, GOAL_RANGE),
        new_per_day=_int(key_new, DEFAULT_NEW_PER_DAY, NEW_PER_DAY_RANGE),
    )


def set_settings(
    con: sqlite3.Connection,
    *,
    goal: Optional[int] = None,
    new_per_day: Optional[int] = None,
    language: Optional[str] = None,
) -> Settings:
    """Store *language*'s daily goal and/or new-item cap (clamped; default
    German).  Commits."""
    con.execute(storage.DDL_SETTINGS)
    key_goal, key_new = setting_keys(language)
    for key, value, bounds in ((key_goal, goal, GOAL_RANGE),
                               (key_new, new_per_day, NEW_PER_DAY_RANGE)):
        if value is not None:
            con.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(_clamp(value, bounds))),
            )
    con.commit()
    return get_settings(con, language)


# ---------------------------------------------------------------------------
# Today's plan
# ---------------------------------------------------------------------------

@dataclass
class TodayPlan:
    """What today asks for, and how far along it is.

    ``review_ids`` / ``new_ids`` are the items still planned for today, in
    the order to practise them.  Counts already done today are in
    ``reviews_done`` / ``new_done``.
    """

    today: date
    goal: int
    new_cap: int                    # today's new-item cap (0 on a welcome-back day)
    reviews_done: int
    new_done: int
    review_ids: list[int]
    new_ids: list[int]
    waiting: int                    # ready to review but beyond today's plan
    welcome_back: bool
    gap_days: Optional[int]         # days since the last answer before today
    warm_up_ids: list[int] = field(default_factory=list)
    #: ``[(date, reviews), ...]`` for today and the next days, smoothed by the goal.
    forecast: list[tuple[date, int]] = field(default_factory=list)
    #: Reviews projected beyond the forecast window.
    later: int = 0

    @property
    def reviews_left(self) -> int:
        return len(self.review_ids)

    @property
    def new_left(self) -> int:
        return len(self.new_ids)

    @property
    def remaining(self) -> int:
        return self.reviews_left + self.new_left

    @property
    def done_today(self) -> int:
        return self.reviews_done + self.new_done

    @property
    def planned_today(self) -> int:
        """Today's plan size: what is done plus what is left."""
        return self.done_today + self.remaining

    @property
    def done_for_today(self) -> bool:
        return self.remaining == 0

    @property
    def item_ids(self) -> list[int]:
        """Items still planned, in practice order (issue #63).

        The welcome-back warm-up comes first; then new items are mixed in
        among the reviews (see :func:`interleave`).
        """
        n_warm = len(self.warm_up_ids)
        return (self.review_ids[:n_warm]
                + interleave(self.review_ids[n_warm:], self.new_ids))

    def as_dict(self) -> dict:
        """JSON-friendly summary (used by the API)."""
        return {
            "date": self.today.isoformat(),
            "goal": self.goal,
            "new_cap": self.new_cap,
            "reviews_done": self.reviews_done,
            "new_done": self.new_done,
            "reviews_left": self.reviews_left,
            "new_left": self.new_left,
            "done_today": self.done_today,
            "planned_today": self.planned_today,
            "remaining": self.remaining,
            "done_for_today": self.done_for_today,
            "waiting": self.waiting,
            "welcome_back": self.welcome_back,
            "gap_days": self.gap_days,
            "warm_up": len(self.warm_up_ids),
        }


def interleave(reviews: list[int], new: list[int],
               every: int = REVIEWS_PER_NEW) -> list[int]:
    """Mix *new* items in among *reviews*: one new item after every *every*
    reviews while both remain, then whatever is left of either list.

    Both lists keep their own order.  ``interleave([1, 2, 3, 4], [9, 8])``
    is ``[1, 2, 9, 3, 4, 8]``.
    """
    every = max(1, every)
    out: list[int] = []
    r = n = 0
    while r < len(reviews) and n < len(new):
        out.extend(reviews[r:r + every])
        r += every
        out.append(new[n])
        n += 1
    return out + reviews[r:] + new[n:]


def last_active_before(con: sqlite3.Connection, today: date,
                       language: Optional[str] = None) -> Optional[date]:
    """Local date of the most recent answer given before *today* (in
    *language* when given, else in any language)."""
    start_local = datetime.combine(today, time.min).astimezone()
    cutoff = start_local.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    if language is not None and storage.has_language_column(con):
        ts = con.execute(
            "SELECT MAX(a.ts) FROM attempts a JOIN vocab_items v ON v.id = a.vocab_id "
            "WHERE a.ts < ? AND v.language = ?", (cutoff, language)).fetchone()[0]
    else:
        ts = con.execute("SELECT MAX(ts) FROM attempts WHERE ts < ?", (cutoff,)).fetchone()[0]
    return srs.local_date_of(ts) if ts else None


def lateness(box: int, due: date, today: date) -> float:
    """Days late relative to the item's interval (box 0 counts as 1 day)."""
    interval = srs.INTERVALS[min(max(box, 0), srs.MAX_BOX)]
    return max(0, (today - due).days) / max(1, interval)


def smooth_forecast(
    ready_after_today: int,
    falling_due: list[int],
    goal: int,
    today_reviews: int,
) -> tuple[list[int], int]:
    """Project the daily review load if the goal is done each day.

    *today_reviews* is today's bar (reviews still planned today);
    *ready_after_today* is what is ready but not planned today, carried into
    tomorrow; *falling_due[k]* is how many items fall due on day *k + 1*.
    Returns ``(loads, carry)``: one load per day (today first) and what is
    still waiting after the last day.
    """
    loads = [today_reviews]
    carry = ready_after_today
    for natural in falling_due:
        available = carry + natural
        load = min(goal, available)
        loads.append(load)
        carry = available - load
    return loads, carry


def today_plan(
    con: sqlite3.Connection,
    *,
    today: Optional[date] = None,
    source: Optional[str] = None,
    source_prefix: Optional[str] = None,
    default_pipeline_only: bool = False,
    days: int = 7,
    settings: Optional[Settings] = None,
    language: Optional[str] = storage.DEFAULT_LANGUAGE,
) -> TodayPlan:
    """Build today's plan for the items matching the source filter.

    Default: all sources, German items only (*language*, #100), with that
    language's goal and new-item cap (#102; German's for ``None``).  Reads only (needs the ``review_state`` table,
    which :func:`storage.init_db` creates; without it every item is new).
    """
    today = today or srs.today()
    settings = settings or get_settings(con, language)
    goal = settings.goal
    today_iso = today.isoformat()
    frag, params, _ = storage.vocab_filter(con, source, source_prefix, default_pipeline_only,
                                           language)

    if _has_table(con, "review_state"):
        rows = con.execute(
            "SELECT v.id, r.box, r.due_date, r.introduced_on, r.last_reviewed "
            "FROM vocab_items v LEFT JOIN review_state r ON r.vocab_id = v.id "
            f"WHERE {frag}",
            params,
        ).fetchall()
    else:
        rows = [(r[0], None, None, None, None) for r in con.execute(
            f"SELECT v.id, NULL FROM vocab_items v WHERE {frag}", params)]

    gap_last = last_active_before(con, today, language)
    gap_days = (today - gap_last).days if gap_last else None
    welcome_back = gap_days is not None and gap_days >= WELCOME_BACK_GAP_DAYS
    new_cap = 0 if welcome_back else settings.new_per_day

    window = [today + timedelta(days=i) for i in range(max(days, 1))]
    falling = {d.isoformat(): 0 for d in window[1:]}
    reviews_done = new_done = later_due = 0
    ready: list[tuple[int, int, date]] = []   # (id, box, due) not yet answered today
    ready_answered_today = 0                  # due again today after an answer today
    new_pool: list[int] = []
    for vid, box, due, intro, last in rows:
        if box is None:
            new_pool.append(vid)
            continue
        if intro == today_iso:
            new_done += 1
        elif last == today_iso:
            reviews_done += 1
        if due <= today_iso:
            if last == today_iso:
                ready_answered_today += 1
            else:
                ready.append((vid, box, date.fromisoformat(due)))
        elif due in falling:
            falling[due] += 1
        else:
            later_due += 1

    review_slots = max(0, goal - reviews_done)
    ready.sort(key=lambda r: (r[1], -lateness(r[1], r[2], today), r[2], r[0]))

    warm_up: list[int] = []
    if welcome_back and review_slots and ready:
        acc = _accuracy(con, [r[0] for r in ready])
        easiest = sorted(ready, key=lambda r: (-r[1], -acc.get(r[0], 0.0),
                                               r[2], r[0]))
        warm_up = [r[0] for r in easiest[:min(WARM_UP_SIZE, review_slots)]]
    warm_set = set(warm_up)
    rest = [r[0] for r in ready if r[0] not in warm_set]
    review_ids = warm_up + rest[:max(0, review_slots - len(warm_up))]

    new_slots = max(0, new_cap - new_done)
    new_pool.sort(reverse=True)               # newest imports first
    new_ids = new_pool[:new_slots]

    waiting = len(ready) - len(review_ids)
    loads, carry = smooth_forecast(
        ready_after_today=waiting + ready_answered_today,
        falling_due=[falling[d.isoformat()] for d in window[1:]],
        goal=goal,
        today_reviews=len(review_ids),
    )
    return TodayPlan(
        today=today, goal=goal, new_cap=new_cap,
        reviews_done=reviews_done, new_done=new_done,
        review_ids=review_ids, new_ids=new_ids, waiting=waiting,
        welcome_back=welcome_back, gap_days=gap_days, warm_up_ids=warm_up,
        forecast=list(zip(window, loads)), later=carry + later_due,
    )


def _accuracy(con: sqlite3.Connection, ids: list[int]) -> dict[int, float]:
    if not ids:
        return {}
    ph = ", ".join("?" * len(ids))
    return dict(con.execute(
        f"SELECT vocab_id, AVG(is_correct) FROM attempts WHERE vocab_id IN ({ph}) "
        "GROUP BY vocab_id", ids,
    ).fetchall())


def plan_items(con: sqlite3.Connection, plan: TodayPlan) -> list[dict]:
    """Vocab dicts for the items still planned today, in plan order.

    Same keys as :func:`storage.select_practice_items` (``due`` is True for
    reviews, False for new items), so the drill code works unchanged, plus
    ``new`` (True for an item never answered before, issue #63).
    """
    ids = plan.item_ids
    by_id = {r["id"]: r for r in storage.fetch_vocab_by_ids(con, ids)}
    examples = storage.fetch_cloze_examples(con, ids)
    review_set = set(plan.review_ids)
    new_set = set(plan.new_ids)
    out = []
    for vid in ids:
        row = by_id.get(vid)
        if row is None:
            continue
        out.append({
            "id": vid, "de": row["de"], "de_mit_artikel": row["de_mit_artikel"],
            "en": row["en"], "notes": row["notes"], "source": row["source"],
            "word_type": row["word_type"], "language": row["language"],
            "due": vid in review_set, "new": vid in new_set,
            "examples": examples.get(vid, []),
        })
    return out
