"""
pages/3_Practice.py — Interactive drill session.

State machine phases: "config" → "question" → "answer" → "summary"
All session state keys are prefixed with "practice_".

The config phase leads with today's plan (issue #59, ``german_pipeline.daily``):
at most the daily goal of reviews plus a few new items, a warm-up after a
break, and a "done for today" state.  New items are mixed in among the
reviews (issue #63), marked "New word" on the question card, and the
question header shows how many of the session's items are new.  Extra
practice ("keep going") is optional and uses the session options below it.

The daily streak, XP and level, the daily goal and streak freezes (issues
#11, #12, #35; shown here since #81) come from the engine, as on the phone
app: before the session, on every answer (XP earned, goal progress, goal
reached, freeze earned, level-up) and in the summary.
"""

from __future__ import annotations

from html import escape as html_escape
import random
import time
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from german_pipeline import (contrast, daily, drills, explainers, goals, latency, sep_verbs, sessions, srs,
                             storage, streak, xp)
from german_pipeline import grade as grade_module
from ui_utils import (
    MODE_ALLOWED_TYPES,
    auto_resolve_source,
    build_plotly_layout,
    engagement_note_html,
    fmt_xp,
    get_db_path,
    get_language,
    get_plotly_colors,
    language_name,
    list_sources,
    load_engagement,
    open_db,
)

# ---------------------------------------------------------------------------
# Display metadata
# ---------------------------------------------------------------------------

DRILL_LABELS: dict[str, tuple[str, str]] = {
    "en_to_de":      ("Translate",  "#3182CE"),
    "article":       ("Articles",   "#805AD5"),
    "mcq_en_to_de":  ("MCQ",        "#DD6B20"),
    "mcq_article":   ("MCQ",        "#DD6B20"),
    "cloze":         ("Cloze",      "#38B2AC"),
    "sep_verb":      ("Verb",       "#2F855A"),
    "grammar_form":   ("Grammar",    "#B7791F"),
    "grammar_choice": ("Grammar",    "#B7791F"),
    "contrast":       ("More natural", "#C05621"),
}

MODE_META: dict[str, tuple[str, str, str]] = {
    "mixed":     ("🎲", "Mixed",       "All drill types — keeps sessions varied"),
    "translate": ("🔄", "Translate",   "English → German free-text input"),
    "articles":  ("🗂️", "Articles",    "der / die / das recall"),
    "cloze":     ("✏️", "Cloze",       "Fill in the blank in a sentence (incl. separable verbs)"),
    "mcq":       ("🔤", "MCQ",         "Pick the correct answer from four options"),
}

# ---------------------------------------------------------------------------
# CSS — injected once per phase render
# ---------------------------------------------------------------------------

def _inject_css() -> None:
    st.markdown("""
<style>
/* ── Page header ──────────────────────────────────────────── */
.practice-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 1.4rem;
}
.practice-title {
    font-size: 1.5rem;
    font-weight: 800;
    color: var(--text-color);
    letter-spacing: -0.01em;
}
.phase-badge {
    font-size: 0.65rem;
    font-weight: 700;
    letter-spacing: 0.11em;
    text-transform: uppercase;
    padding: 0.22rem 0.6rem;
    border-radius: 4px;
    background: rgba(49,130,206,0.12);
    color: #3182CE;
    border: 1px solid rgba(49,130,206,0.22);
}

/* ── Section labels ───────────────────────────────────────── */
.section-lbl {
    font-size: 0.64rem;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: color-mix(in srgb, var(--text-color) 28%, transparent);
    margin: 1.1rem 0 0.55rem;
    display: flex;
    align-items: center;
    gap: 0.5rem;
}
.section-lbl::after {
    content: '';
    flex: 1;
    height: 1px;
    background: color-mix(in srgb, var(--text-color) 6%, transparent);
}

/* ── Progress row ─────────────────────────────────────────── */
.progress-meta {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 0.78rem;
    color: color-mix(in srgb, var(--text-color) 35%, transparent);
    margin-bottom: 0.4rem;
}
.score-pill {
    display: flex;
    gap: 0.75rem;
    font-weight: 700;
    font-size: 0.8rem;
}
.score-correct { color: #68D391; }
.score-wrong   { color: #FC8181; }
/* Daily goal and session XP (#81) */
.score-goal { opacity: 0.75; }
.score-goal.met { color: #68D391; opacity: 1; }
.score-xp { color: #B794F4; }
.xp-gain {
    display: inline-block; margin-left: 0.5rem; padding: 0.1rem 0.55rem;
    border-radius: 999px; font-size: 0.85rem; font-weight: 700; vertical-align: 0.1rem;
    color: #B794F4; border: 1px solid currentColor;
}
.result-extra { font-size: 0.9rem; font-weight: 700; margin-top: 0.5rem; }

/* ── Drill badge ──────────────────────────────────────────── */
.drill-badge {
    display: inline-block;
    font-size: 0.6rem;
    font-weight: 800;
    letter-spacing: 0.13em;
    text-transform: uppercase;
    padding: 0.2rem 0.65rem;
    border-radius: 4px;
    margin-bottom: 1rem;
}

/* New word marker next to the drill badge (issue #63) */
.new-badge {
    display: inline-block;
    font-size: 0.6rem;
    font-weight: 800;
    letter-spacing: 0.13em;
    text-transform: uppercase;
    padding: 0.2rem 0.65rem;
    border-radius: 4px;
    margin: 0 0 1rem 0.4rem;
    background: rgba(214,158,46,0.13);
    color: #D69E2E;
    border: 1px solid rgba(214,158,46,0.3);
}

/* ── Question prompt ──────────────────────────────────────── */
.question-prompt {
    font-size: 1.35rem;
    font-weight: 700;
    color: var(--text-color);
    line-height: 1.45;
    margin-bottom: 1.6rem;
    padding: 0.25rem 0;
}

/* ── MCQ radio styling ────────────────────────────────────── */
div[data-testid="stRadio"] > label {
    font-size: 0.7rem;
    font-weight: 700;
    color: color-mix(in srgb, var(--text-color) 35%, transparent);
    letter-spacing: 0.09em;
    text-transform: uppercase;
    margin-bottom: 0.2rem;
}
div[data-testid="stRadio"] div[role="radiogroup"] label {
    display: flex;
    align-items: center;
    padding: 0.7rem 1rem;
    margin: 0.25rem 0;
    border-radius: 8px;
    border: 1px solid color-mix(in srgb, var(--text-color) 9%, transparent);
    background: color-mix(in srgb, var(--text-color) 3%, transparent);
    cursor: pointer;
    transition: background 0.12s, border-color 0.12s;
    font-size: 0.92rem;
    color: color-mix(in srgb, var(--text-color) 78%, transparent);
}
div[data-testid="stRadio"] div[role="radiogroup"] label:hover {
    background: rgba(49,130,206,0.08);
    border-color: rgba(49,130,206,0.3);
}

/* ── Answer result card ───────────────────────────────────── */
.result-card {
    border-radius: 12px;
    padding: 2rem 2rem 1.75rem;
    text-align: center;
    margin-bottom: 1.25rem;
}
.result-icon   { font-size: 3rem; line-height: 1; margin-bottom: 0.55rem; }
.result-label  { font-size: 1.15rem; font-weight: 800; margin-bottom: 0.25rem; }
.result-answer { font-size: 1.65rem; font-weight: 700; margin-top: 0.3rem; }
.result-detail { font-size: 0.8rem; margin-top: 0.4rem; opacity: 0.5; }
/* Response-time badge next to "Correct!" (issue #15) */
.latency-badge {
    display: inline-block; margin-left: 0.5rem; padding: 0.1rem 0.55rem;
    border-radius: 999px; font-size: 0.85rem; font-weight: 700; vertical-align: 0.1rem;
    border: 1px solid currentColor;
}
.latency-fast { color: #68D391; }
.latency-okay { color: #ECC94B; }
.latency-slow { color: #F6AD55; }

/* ── Summary hero ─────────────────────────────────────────── */
.summary-hero {
    background: linear-gradient(135deg, #1a365d 0%, #2b6cb0 100%);
    border-radius: 12px;
    padding: 1.75rem 2.25rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 1.25rem;
}
.summary-score {
    font-size: 3.2rem;
    font-weight: 900;
    color: #fff;
    line-height: 1;
}
.summary-score-sub {
    font-size: 0.7rem;
    color: rgba(255,255,255,0.4);
    letter-spacing: 0.07em;
    text-transform: uppercase;
    margin-top: 0.35rem;
}
.summary-pct {
    font-size: 3.2rem;
    font-weight: 900;
    line-height: 1;
    text-align: right;
}
.summary-mode-pill {
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    padding: 0.2rem 0.6rem;
    border-radius: 4px;
    background: rgba(255,255,255,0.12);
    color: rgba(255,255,255,0.65);
    display: inline-block;
    margin-top: 0.6rem;
}

/* ── Today's plan (issue #59) ─────────────────────────────── */
.plan-note {
    border-radius: 8px;
    padding: 0.75rem 1rem;
    margin: 0.25rem 0 0.75rem;
    font-size: 0.92rem;
    line-height: 1.45;
    background: rgba(49,130,206,0.08);
    border: 1px solid rgba(49,130,206,0.22);
}
.plan-note.done {
    background: rgba(72,187,120,0.10);
    border-color: rgba(72,187,120,0.30);
}
.plan-note b { font-weight: 700; }

/* ── Stat card (summary row) ──────────────────────────────── */
.stat-card-sm {
    background: var(--secondary-background-color);
    border: 1.5px solid rgba(128,128,128,0.40);
    border-radius: 8px;
    padding: 0.8rem 1rem;
    text-align: center;
}
.stat-card-sm .sc-num {
    font-size: 1.7rem;
    font-weight: 800;
    color: var(--text-color);
    line-height: 1;
}
.stat-card-sm .sc-lbl {
    font-size: 0.62rem;
    font-weight: 700;
    letter-spacing: 0.09em;
    text-transform: uppercase;
    color: color-mix(in srgb, var(--text-color) 30%, transparent);
    margin-top: 0.25rem;
}
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reset_practice() -> None:
    for key in list(st.session_state.keys()):
        if key.startswith("practice_"):
            del st.session_state[key]


def _pick_drill(item: dict, items: list[dict], rng: random.Random, allowed):
    """Today's plan never skips an item (falls back to any drill type);
    extra sessions skip items that fit no drill of the mode."""
    if st.session_state.get("practice_kind") == "plan":
        return drills.pick_plan_drill(item, items, rng, allowed)
    return drills.pick_drill_with_pool(item, items, rng, allowed)


def _start_session(items: list[dict], *, kind: str, mode: str, n: int,
                   seed, welcome_back: bool = False) -> None:
    """Pick the first drill and switch to the question phase."""
    rng = random.Random(seed)
    allowed_types = MODE_ALLOWED_TYPES[mode]
    st.session_state["practice_kind"] = kind
    first_drill = first_item = None
    first_idx = 0
    for idx, item in enumerate(items):
        result = _pick_drill(item, items, rng, allowed_types)
        if result is not None:
            first_drill, first_item, first_idx = result, item, idx
            break
    if first_drill is None:
        st.warning(f"No items eligible for mode '{mode}'. "
                   "Try 'mixed' or import more vocabulary.")
        st.stop()
    language = get_language()
    con = open_db(get_db_path())
    try:
        goal = goals.status(con, language=language)
    finally:
        con.close()
    st.session_state.update({
        "practice_phase":         "question",
        # Issue #103: the session keeps the language it started in.
        "practice_language":      language,
        "practice_kind":          kind,
        "practice_welcome_back":  welcome_back,
        "practice_mode":          mode,
        "practice_n":             min(n, len(items)) if kind == "plan" else n,
        "practice_n_new":         sum(1 for it in items[:n] if it.get("new")),
        "practice_items":         items,
        "practice_rng":           rng,
        "practice_allowed":       allowed_types,
        "practice_q_num":         0,
        "practice_item_idx":      first_idx,
        "practice_current_item":  first_item,
        "practice_current_drill": first_drill,
        "practice_n_correct":     0,
        "practice_correct_latencies": [],
        "practice_attempt_log":   [],
        "practice_t_start":       time.perf_counter(),
        # Issues #12 / #35 (#81): XP this session, live goal progress.
        "practice_xp_earned":     0,
        "practice_level_up":      None,
        "practice_goal":          {"goal": goal.goal, "done": goal.done, "met": goal.met},
        # Issue #17: stored with every answer, compared with the previous session.
        "practice_session_id":    sessions.new_session_id(),
    })
    st.rerun()


def _score_pill_html(n_correct: int, n_wrong: int) -> str:
    """✅ / ❌ counts plus today's goal and this session's XP (#81)."""
    goal = st.session_state.get("practice_goal")
    earned = st.session_state.get("practice_xp_earned", 0)
    extra = ""
    if goal:
        extra += (f'<span class="score-goal{" met" if goal["met"] else ""}" title="Daily goal">'
                  f'🎯 {goal["done"]}/{goal["goal"]}</span>')
    if earned:
        extra += f'<span class="score-xp" title="XP this session">+{fmt_xp(earned)} XP</span>'
    return (f'<div class="score-pill" style="margin-top:-0.75rem;margin-bottom:0.5rem;">'
            f'<span class="score-correct">✅ {n_correct}</span>'
            f'<span class="score-wrong">❌ {n_wrong}</span>{extra}</div>')


def _plan_html(plan: daily.TodayPlan) -> str:
    """Today's plan in friendly words (no backlog size, no 'overdue')."""
    if plan.done_for_today:
        done = plan.done_today
        return ('<div class="plan-note done">🎉 <b>Done for today.</b> '
                f'You practised {done} item{"s" if done != 1 else ""} today. '
                'Anything more is a bonus — keep going below if you feel like it.</div>')
    parts = []
    if plan.reviews_left:
        parts.append(f'{plan.reviews_left} to review')
    if plan.new_left:
        parts.append(f'{plan.new_left} new')
    html = ''
    if plan.welcome_back and not plan.done_today:
        html += ('<div class="plan-note">👋 <b>Welcome back!</b> Today starts with a few words '
                 'you know well, and no new words — just a gentle restart. '
                 'The rest is spread over the next days.</div>')
    started = f' · {plan.done_today} done so far' if plan.done_today else ''
    html += (f'<div class="plan-note"><b>Today’s plan:</b> {" · ".join(parts)}'
             f'{started}.</div>')
    return html


def _drill_badge_html(drill_type: str, is_new: bool = False) -> str:
    label, color = DRILL_LABELS.get(drill_type, ("Drill", "#718096"))
    html = (
        f'<span class="drill-badge" style="'
        f'background:{color}22;color:{color};border:1px solid {color}44;">'
        f'{label}</span>'
    )
    if is_new:
        html += '<span class="new-badge" title="A word you have not practised before">✨ New word</span>'
    return html


def _mark_new(con, items: list[dict]) -> None:
    """Set ``item["new"]`` for items never answered (no review_state row).

    Today's plan items already carry it (``daily.plan_items``); this does the
    same for extra practice.
    """
    ids = [it["id"] for it in items]
    if not ids:
        return
    ph = ", ".join("?" * len(ids))
    scheduled = {r[0] for r in con.execute(
        f"SELECT vocab_id FROM review_state WHERE vocab_id IN ({ph})", ids)}
    for it in items:
        it["new"] = it["id"] not in scheduled


def _question_meta_html(q_num: int, n: int) -> str:
    """'Question 4 of 20 · 3 new' (the new/review split of today's plan, issue #63)."""
    meta = f'Question {q_num + 1} of {n}'
    n_new = st.session_state.get("practice_n_new", 0)
    if st.session_state.get("practice_kind") == "plan" and n_new:
        meta += f' · {n_new} new'
    return f'<div class="progress-meta"><span>{meta}</span></div>'


# ---------------------------------------------------------------------------
# Guard: DB must exist
# ---------------------------------------------------------------------------

db_path = get_db_path()
if not Path(db_path).exists():
    st.title("🎓 Practice")
    st.error("Database not found. Open ⚙️ Database settings in the sidebar and click **Initialize DB**.")
    st.stop()

# Make sure the review schedule exists (creates review_state and seeds it
# from past attempts on first run; a no-op afterwards).
_con = open_db(db_path)
try:
    storage.init_db(_con)
finally:
    _con.close()

# ---------------------------------------------------------------------------
# Phase router
# ---------------------------------------------------------------------------

phase = st.session_state.get("practice_phase", "config")
# The sidebar's language (issue #103); a running session keeps its own.
lang = (get_language() if phase == "config"
        else st.session_state.get("practice_language") or get_language())
_inject_css()

# ============================================================
# PHASE: config
# ============================================================

if phase == "config":

    st.markdown(f"## 🎓 Practice · {language_name(lang)}")
    st.markdown('<div class="phase-badge" style="margin-bottom:0.75rem;display:inline-block;">Session Setup</div>', unsafe_allow_html=True)

    # ── Today's plan (issue #59) ──────────────────────────────────────
    con = open_db(db_path)
    try:
        plan = daily.today_plan(con, language=lang)   # all sources, same as Home and the API
        settings = daily.get_settings(con, lang)
        engagement = load_engagement(con, language=lang)   # streak, XP, goal (#81)
    finally:
        con.close()

    with st.container(border=True):
        st.markdown('<div class="section-lbl">Today’s Plan</div>', unsafe_allow_html=True)
        st.markdown(_plan_html(plan), unsafe_allow_html=True)
        if plan.planned_today:
            st.progress(min(1.0, plan.done_today / plan.planned_today),
                        text=f"{plan.done_today} of {plan.planned_today} done today")
        st.markdown(f'<div class="plan-note">{engagement_note_html(engagement)}</div>',
                    unsafe_allow_html=True)
        with st.expander("Daily goal"):
            g1, g2 = st.columns(2)
            new_goal = g1.number_input(
                "Reviews per day", min_value=daily.GOAL_RANGE[0], max_value=daily.GOAL_RANGE[1],
                value=settings.goal, step=5,
                help="Today's plan shows at most this many reviews, most at-risk first. "
                     "Anything else waits for the next days. It is also the daily goal: "
                     "meeting it 3 days in a row earns a streak freeze (up to 2), and a day "
                     "without practice uses one, so the streak survives.")
            new_cap = g2.number_input(
                "New words per day", min_value=daily.NEW_PER_DAY_RANGE[0],
                max_value=daily.NEW_PER_DAY_RANGE[1], value=settings.new_per_day, step=5,
                help="New words added to today's plan (none on the first day back after a break).")
            if st.button("Save daily goal",
                         disabled=(new_goal, new_cap) == (settings.goal, settings.new_per_day)):
                con = open_db(db_path)
                try:
                    daily.set_settings(con, goal=int(new_goal), new_per_day=int(new_cap),
                                       language=lang)
                finally:
                    con.close()
                st.rerun()

    with st.container(border=True):
        # ── Drill mode ────────────────────────────────────────────────
        st.markdown('<div class="section-lbl">Drill Mode</div>', unsafe_allow_html=True)

        mode = st.segmented_control(
            "Drill mode",
            options=list(MODE_META.keys()),
            format_func=lambda m: f"{MODE_META[m][0]}  {MODE_META[m][1]}",
            default="mixed",
            label_visibility="collapsed",
            key="practice_cfg_mode",
        )
        if mode:
            _, _, desc = MODE_META[mode]
            st.markdown(
                f'<div style="font-size:0.78rem;color:color-mix(in srgb, var(--text-color) 35%, transparent);'
                f'margin:-0.15rem 0 0.25rem;padding:0 0.15rem;">{desc}</div>',
                unsafe_allow_html=True,
            )

        # ── Session options (extra practice) ──────────────────────────
        st.markdown('<div class="section-lbl">Extra Practice Options</div>', unsafe_allow_html=True)

        con = open_db(db_path)
        try:
            sources = list_sources(con)
        finally:
            con.close()

        source_options = ["Auto (latest pipeline)", "All sources"] + sources
        col1, col2, col3 = st.columns([3, 3, 2])

        n_questions = col1.slider(
            "Number of questions",
            min_value=5, max_value=50, value=10, step=5,
        )
        source_choice = col2.selectbox("Vocabulary source", source_options)
        seed_input = col3.number_input(
            "Seed (0 = random)",
            min_value=0, max_value=999999, value=0, step=1,
            help="Set a non-zero seed for a reproducible session.",
        )

        st.markdown('<div style="height:0.25rem"></div>', unsafe_allow_html=True)

    # ── Launch buttons ────────────────────────────────────────────────
    st.markdown('<div style="height:0.25rem"></div>', unsafe_allow_html=True)
    if not plan.done_for_today:
        n_left = plan.remaining
        if st.button(f"Start today’s plan →  ({n_left} item{'s' if n_left != 1 else ''})",
                     type="primary", use_container_width=True):
            con = open_db(db_path)
            try:
                plan = daily.today_plan(con, language=lang)
                plan_items = daily.plan_items(con, plan)
            finally:
                con.close()
            seed = int(seed_input) if seed_input != 0 else None
            _start_session(plan_items, kind="plan", mode=mode or "mixed",
                           n=len(plan_items), seed=seed, welcome_back=plan.welcome_back)
    extra_label = "Keep going →" if plan.done_for_today else "Extra practice instead →"
    if st.button(extra_label, type="primary" if plan.done_for_today else "secondary",
                 use_container_width=True,
                 help="Optional: ready and weak items beyond today's plan, with the options above."):
        con = open_db(db_path)
        try:
            if source_choice == "Auto (latest pipeline)":
                try:
                    source, source_prefix = auto_resolve_source(con, None, None, lang)
                except ValueError as e:
                    st.error(str(e))
                    st.stop()
            elif source_choice == "All sources":
                source, source_prefix = None, None
            else:
                source, source_prefix = source_choice, None

            chosen_mode = mode or "mixed"
            is_mixed    = chosen_mode == "mixed"
            fetch_n     = n_questions if is_mixed else n_questions * 3
            seed        = int(seed_input) if seed_input != 0 else None

            items = storage.select_practice_items(
                con,
                fetch_n,
                source=source,
                source_prefix=source_prefix,
                default_pipeline_only=(
                    source is None
                    and source_prefix is None
                    and source_choice == "Auto (latest pipeline)"
                ),
                seed=seed,
                language=lang,
            )
            _mark_new(con, items)
        finally:
            con.close()

        if not items:
            st.warning("No vocab items found for the given filter. Import some vocabulary first.")
            st.stop()

        _start_session(items, kind="extra", mode=chosen_mode, n=n_questions, seed=seed)


# ============================================================
# PHASE: question
# ============================================================

elif phase == "question":
    q_num     = st.session_state["practice_q_num"]
    n         = st.session_state["practice_n"]
    drill     = st.session_state["practice_current_drill"]
    n_correct = st.session_state["practice_n_correct"]
    n_wrong   = q_num - n_correct
    drill_type, prompt, gold_answer, choices, correct_idx = drill

    # ── Header ────────────────────────────────────────────────────────
    st.markdown("## 🎓 Practice")
    st.markdown(_score_pill_html(n_correct, n_wrong), unsafe_allow_html=True)

    # ── Progress bar ──────────────────────────────────────────────────
    st.markdown(_question_meta_html(q_num, n), unsafe_allow_html=True)
    st.progress(q_num / n)

    st.markdown('<div style="height:0.5rem"></div>', unsafe_allow_html=True)

    # ── Question card ─────────────────────────────────────────────────
    with st.container(border=True):
        current = st.session_state.get("practice_current_item") or {}
        st.markdown(_drill_badge_html(drill_type, bool(current.get("new"))),
                    unsafe_allow_html=True)

        if drill_type in ("cloze", "sep_verb", "grammar_form", "contrast"):
            heading = {"sep_verb": "Fill in the verb",
                       "grammar_form": explainers.title_for(current) or "Fill in the blank",
                       "contrast": "A more natural way to say it",
                       }.get(drill_type, "Fill in the blank")
            st.markdown(
                '<div style="font-size:0.75rem;color:color-mix(in srgb, var(--text-color) 35%, transparent);'
                'text-transform:uppercase;letter-spacing:0.07em;margin-bottom:0.5rem;">'
                f'{heading}</div>',
                unsafe_allow_html=True,
            )
        if drill_type == "sep_verb":
            st.caption(sep_verbs.INSTRUCTION)
        elif drill_type in explainers.DRILL_TYPES:
            st.caption(explainers.instruction_for(current, drill_type) or "")
        elif drill_type == contrast.DRILL_TYPE:
            st.caption(contrast.INSTRUCTION)
        st.markdown(
            f'<div class="question-prompt">{prompt}</div>',
            unsafe_allow_html=True,
        )

        is_mcq = drill_type in drills.MCQ_TYPES

        if is_mcq:
            labels          = list("ABCD"[: len(choices)])
            display_choices = [f"{lbl})  {ch}" for lbl, ch in zip(labels, choices)]
            selected = st.radio(
                "Choose your answer:",
                options=display_choices,
                index=None,
                key=f"practice_mcq_{q_num}",
            )
            can_submit = selected is not None
        else:
            user_input = st.text_input(
                "Your answer",
                key=f"practice_answer_{q_num}",
                placeholder="Type your German answer…",
                label_visibility="collapsed",
            )
            can_submit = bool(user_input.strip())

    # ── Submit ─────────────────────────────────────────────────────────
    col_submit, col_abandon = st.columns([5, 1])

    if col_submit.button(
        "Submit Answer →",
        disabled=not can_submit,
        type="primary",
        use_container_width=True,
        key=f"submit_{q_num}",
    ):
        t_end       = time.perf_counter()
        latency_ms  = int((t_end - st.session_state.get("practice_t_start", t_end)) * 1000)

        if is_mcq:
            choice_letter = selected.split(")")[0].strip()
            choice_idx    = "ABCD".index(choice_letter)
            is_correct    = choice_idx == correct_idx
            user_answer   = f"{choice_letter}: {choices[choice_idx]}"
            error_tags    = "" if is_correct else ("mcq article" if drill_type == "mcq_article" else "mcq")
            similarity    = None
        else:
            user_answer = user_input.strip()
            is_correct, error_tags, similarity = grade_module.grade(
                drill_type, gold_answer, user_answer,
                st.session_state["practice_current_item"].get("language"),
            )

        item = st.session_state["practice_current_item"]
        today = srs.today()
        con = open_db(db_path)
        # The goal of the item's language (#102), as in the API.
        item_lang = item.get("language") or lang
        try:
            goal_met_before = goals.met_on(con, today, item_lang)
            xp_before = xp.total_xp(con)
            # Logs the attempt (with its XP) and moves the item's Leitner box
            # (srs.py); stores today as a goal day once the goal is met (#35).
            # latency_ms is passed on to srs.interval_days, the hook for
            # TODO(srs-latency).
            review = storage.record_attempt(
                con,
                vocab_id=item["id"], drill_type=drill_type, prompt=prompt,
                user_answer=user_answer, is_correct=is_correct,
                error_tags=error_tags, latency_ms=latency_ms, on=today,
                session_id=st.session_state.get("practice_session_id"),
            )
            earned = xp.attempt_xp(drill_type, is_correct, error_tags)
            goal_now = goals.status(con, today=today, language=item_lang)
            goal_just_met = not goal_met_before and goals.met_on(con, today, item_lang)
            freeze_earned = (goal_just_met
                             and streak.get_streak(con, today=today).freeze_earned_today)
        finally:
            con.close()
        level_up = xp.level_up(xp_before, xp_before + earned)
        st.session_state["practice_xp_earned"] = (
            st.session_state.get("practice_xp_earned", 0) + earned)
        if level_up:
            st.session_state["practice_level_up"] = level_up
        st.session_state["practice_goal"] = {
            "goal": goal_now.goal, "done": goal_now.done, "met": goal_now.met}

        if is_correct:
            st.session_state["practice_n_correct"] += 1
            if latency_ms > 0:
                st.session_state.setdefault("practice_correct_latencies", []).append(latency_ms)

        st.session_state["practice_attempt_log"].append({
            "Q":           q_num + 1,
            "Type":        drill_type,
            "Prompt":      prompt[:60] + "…" if len(prompt) > 60 else prompt,
            "Your answer": user_answer,
            "Expected":    gold_answer,
            "Correct":     "✅" if is_correct else ("⚠️" if error_tags == "near_miss" else "❌"),
            # Time only for correct answers: on mistakes the focus is the correction.
            "Time":        latency.badge(latency_ms) if is_correct else "",
        })
        st.session_state["practice_last_result"] = {
            "latency_ms":  latency_ms,
            "is_correct":  is_correct,
            "error_tags":  error_tags,
            "similarity":  similarity,
            "user_answer": user_answer,
            "gold_answer": gold_answer,
            "drill_type":  drill_type,
            "item":        item,
            "choices":     choices,
            "correct_idx": correct_idx,
            "srs_box":     review.box,
            "srs_due":     review.due_date,
            "was_due":     item.get("due", False),
            "xp_earned":     earned,
            "goal_just_met": goal_just_met,
            "freeze_earned": freeze_earned,
            "level_up":      level_up,
        }
        st.session_state["practice_phase"] = "answer"
        st.rerun()

    if col_abandon.button("✕ End", use_container_width=True, key=f"abandon_{q_num}",
                          help="End session and see summary"):
        st.session_state["practice_phase"] = "summary"
        st.rerun()


# ============================================================
# PHASE: answer
# ============================================================

elif phase == "answer":
    q_num = st.session_state["practice_q_num"]
    n     = st.session_state["practice_n"]
    res   = st.session_state["practice_last_result"]
    n_correct = st.session_state["practice_n_correct"]
    n_wrong   = (q_num + 1) - n_correct

    # ── Header ────────────────────────────────────────────────────────
    st.markdown("## 🎓 Practice")
    st.markdown(_score_pill_html(n_correct, n_wrong), unsafe_allow_html=True)

    st.markdown(_question_meta_html(q_num, n), unsafe_allow_html=True)
    st.progress((q_num + 1) / n)
    st.markdown('<div style="height:0.5rem"></div>', unsafe_allow_html=True)

    # ── Result card ───────────────────────────────────────────────────
    if res["is_correct"]:
        bg     = "rgba(72,187,120,0.1)"
        border = "rgba(72,187,120,0.3)"
        icon   = "✅"
        label  = "Correct!"
        label_color = "#68D391"
    elif res["error_tags"] == "near_miss":
        bg     = "rgba(236,201,75,0.1)"
        border = "rgba(236,201,75,0.3)"
        icon   = "⚠️"
        pct    = int(res["similarity"] * 100) if res["similarity"] is not None else 0
        label  = f"Close!  ({pct}% match)"
        label_color = "#ECC94B"
    else:
        bg     = "rgba(252,129,129,0.1)"
        border = "rgba(252,129,129,0.3)"
        icon   = "❌"
        label  = "Incorrect"
        label_color = "#FC8181"

    gold_html = res["gold_answer"]

    if res["drill_type"] in drills.MCQ_TYPES and not res["is_correct"]:
        ci   = res["correct_idx"]
        gold_html = f"{'ABCD'[ci]}) {res['choices'][ci]}"

    your_html = (
        f'<div class="result-detail">You answered: {res["user_answer"]}</div>'
        if not res["is_correct"] else ""
    )
    # Typo / umlaut-ß note (grade.feedback_note, shared with the API).
    note = grade_module.feedback_note(res["is_correct"], res["error_tags"], res["gold_answer"],
                                      item=res.get("item"))
    if note:
        your_html += f'<div class="result-detail">✏️ {html_escape(note)}</div>'

    # Response time, on correct answers only (fast = automatic recall)
    badge_html = ""
    tier = latency.tier(res.get("latency_ms")) if res["is_correct"] else None
    if tier:
        tip = {"fast": "Fast: under 3 s", "okay": "Okay: 3–8 s",
               "slow": "Slow: 8 s or more, worth more practice"}[tier]
        badge_html = (f'<span class="latency-badge latency-{tier}" title="{tip}">'
                      f'{latency.badge(res["latency_ms"])}</span>')
    # XP for this answer (#12); nothing is shown for 0 XP.
    if res.get("xp_earned"):
        badge_html += f'<span class="xp-gain">+{res["xp_earned"]} XP</span>'
    # Daily goal reached, freeze earned, level-up (#35, #12).
    extra_html = ""
    if res.get("goal_just_met"):
        extra_html += ('<div class="result-extra">🎯 Daily goal reached!'
                       + (' 🧊 You earned a streak freeze.' if res.get("freeze_earned") else '')
                       + '</div>')
    if res.get("level_up"):
        extra_html += (f'<div class="result-extra">🎉 Level up! You reached Level '
                       f'{res["level_up"]}.</div>')

    review_html = ""
    if res.get("srs_due") is not None:
        review_html = (
            f'<div class="result-detail">'
            f'{"Review · " if res.get("was_due") else ""}'
            f'{srs.next_review_label(res["srs_box"], res["srs_due"])}</div>'
        )

    st.markdown(
        f'<div class="result-card" style="background:{bg};border:1px solid {border};">'
        f'<div class="result-icon">{icon}</div>'
        f'<div class="result-label" style="color:{label_color};">{label}{badge_html}</div>'
        f'<div class="result-answer" style="color:var(--text-color);">{gold_html}</div>'
        f'{your_html}'
        f'{review_html}'
        f'{extra_html}'
        f'</div>',
        unsafe_allow_html=True,
    )

    # ── Next button ───────────────────────────────────────────────────
    if st.button("Next Question →", type="primary", use_container_width=True):
        new_q_num = q_num + 1

        if new_q_num >= n:
            st.session_state["practice_q_num"] = new_q_num
            st.session_state["practice_phase"]  = "summary"
            st.rerun()
        else:
            items       = st.session_state["practice_items"]
            rng         = st.session_state["practice_rng"]
            allowed     = st.session_state["practice_allowed"]
            current_idx = st.session_state["practice_item_idx"]

            next_drill = next_item = None
            next_idx   = current_idx
            for idx in range(current_idx + 1, len(items)):
                result = _pick_drill(items[idx], items, rng, allowed)
                if result is not None:
                    next_drill = result
                    next_item  = items[idx]
                    next_idx   = idx
                    break

            if next_drill is None:
                st.session_state["practice_q_num"] = new_q_num
                st.session_state["practice_phase"]  = "summary"
                st.rerun()
            else:
                st.session_state.update({
                    "practice_q_num":         new_q_num,
                    "practice_item_idx":      next_idx,
                    "practice_current_item":  next_item,
                    "practice_current_drill": next_drill,
                    "practice_t_start":       time.perf_counter(),
                    "practice_phase":         "question",
                })
                st.rerun()


# ============================================================
# PHASE: summary
# ============================================================

elif phase == "summary":
    q_num     = st.session_state["practice_q_num"]
    n_correct = st.session_state["practice_n_correct"]
    mode      = st.session_state.get("practice_mode", "mixed")
    pct       = int(n_correct / q_num * 100) if q_num else 0
    log       = st.session_state["practice_attempt_log"]
    n_wrong   = q_num - n_correct

    # Colour the accuracy % (no red: a hard session is not a failure, #59)
    if pct >= 80:
        pct_color = "#68D391"
    elif pct >= 55:
        pct_color = "#ECC94B"
    else:
        pct_color = "#63B3ED"

    mode_icon, mode_name, _ = MODE_META.get(mode, ("🎲", mode, ""))

    # ── Summary hero ──────────────────────────────────────────────────
    st.markdown(f"""
<div class="summary-hero">
  <div>
    <div class="summary-score">{n_correct}<span style="font-size:1.5rem;color:rgba(255,255,255,0.35);"> / {q_num}</span></div>
    <div class="summary-score-sub">Questions answered correctly</div>
    <div class="summary-mode-pill">{mode_icon} {mode_name}</div>
  </div>
  <div>
    <div class="summary-pct" style="color:{pct_color};">{pct}%</div>
    <div class="summary-score-sub" style="text-align:right;">Accuracy</div>
  </div>
</div>
""", unsafe_allow_html=True)

    # ── Today's plan (issue #59) ──────────────────────────────────────
    kind = st.session_state.get("practice_kind")
    plan_after = None
    if kind == "plan":
        con = open_db(db_path)
        try:
            plan_after = daily.today_plan(con, language=lang)
        finally:
            con.close()
        notes = []
        if st.session_state.get("practice_welcome_back") and q_num:
            notes.append(f'👋 <b>Welcome back!</b> You still remembered {n_correct} of {q_num}.')
        if plan_after.done_for_today:
            notes.append('🎉 <b>Done for today.</b> Anything more is a bonus.')
        else:
            left = plan_after.remaining
            notes.append(f'{left} item{"s" if left != 1 else ""} left in today’s plan — '
                         'whenever you like.')
        st.markdown(
            f'<div class="plan-note{" done" if plan_after.done_for_today else ""}">'
            + "<br>".join(notes) + '</div>',
            unsafe_allow_html=True,
        )

    # ── Streak, XP and daily goal (#81) ───────────────────────────────
    con = open_db(db_path)
    try:
        engagement = load_engagement(con, language=lang)
        sid = st.session_state.get("practice_session_id")
        session_delta = sessions.delta(con, sid, language=lang) if sid else None
    finally:
        con.close()
    session_xp = st.session_state.get("practice_xp_earned", 0)
    xp_notes = []
    # Accuracy vs. the previous session (#17): factual, neutral colour.
    if session_delta is not None:   # None: fewer than 3 answers, not compared
        xp_notes.append(f'📈 <b>vs. last session:</b> {html_escape(session_delta.label())}')
    if session_xp:
        xp_notes.append(f'✨ <b>+{fmt_xp(session_xp)} XP</b> this session')
    if st.session_state.get("practice_level_up"):
        xp_notes.append(f'🎉 <b>Level up!</b> You reached Level '
                        f'{st.session_state["practice_level_up"]}.')
    st.markdown('<div class="plan-note">' + "<br>".join(xp_notes + [engagement_note_html(engagement)])
                + '</div>', unsafe_allow_html=True)

    # ── Metric row ────────────────────────────────────────────────────
    # Avg response over correct answers; shown from 3 correct answers up (#15)
    avg_ms = latency.session_average_ms(st.session_state.get("practice_correct_latencies", []))
    cols = st.columns(5 if avg_ms is not None else 4)

    def _sm_card(col, num, lbl, tip=""):
        title_attr = f' title="{tip}"' if tip else ""
        col.markdown(
            f'<div class="stat-card-sm"{title_attr}>'
            f'<div class="sc-num">{num}</div>'
            f'<div class="sc-lbl">{lbl}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )

    _sm_card(cols[0], q_num,    "Questions")
    _sm_card(cols[1], n_correct,"Correct")
    _sm_card(cols[2], n_wrong,  "Incorrect")
    _sm_card(cols[3], f"{pct}%","Accuracy")
    if avg_ms is not None:
        _sm_card(cols[4], latency.seconds(avg_ms), "Avg Response",
                 tip="Average time for correct answers. Under 3 s means the word comes automatically.")

    # ── Session log ───────────────────────────────────────────────────
    if log:
        st.markdown('<div class="section-lbl">Session Log</div>', unsafe_allow_html=True)
        log_df = pd.DataFrame(log)
        st.dataframe(log_df, width="stretch", hide_index=True)

        # ── Results chart ─────────────────────────────────────────────
        st.markdown('<div class="section-lbl">Results by Drill Type</div>', unsafe_allow_html=True)

        summary: dict[str, dict[str, int]] = {}
        for row in log:
            dt = row["Type"]
            if dt not in summary:
                summary[dt] = {"correct": 0, "near_miss": 0, "wrong": 0}
            if row["Correct"] == "✅":
                summary[dt]["correct"] += 1
            elif row["Correct"] == "⚠️":
                summary[dt]["near_miss"] += 1
            else:
                summary[dt]["wrong"] += 1

        types = list(summary.keys())
        fig = go.Figure(data=[
            go.Bar(
                name="Correct",
                x=types,
                y=[summary[t]["correct"]   for t in types],
                marker_color="#48BB78",
                marker_line_width=0,
            ),
            go.Bar(
                name="Near-miss",
                x=types,
                y=[summary[t]["near_miss"] for t in types],
                marker_color="#ECC94B",
                marker_line_width=0,
            ),
            go.Bar(
                name="Incorrect",
                x=types,
                y=[summary[t]["wrong"]     for t in types],
                marker_color="#FC8181",
                marker_line_width=0,
            ),
        ])
        _c = get_plotly_colors()
        fig.update_layout(**build_plotly_layout(_c,
            barmode="stack",
            font=dict(size=12),
            xaxis=dict(tickfont=dict(size=11, color=_c["text_muted"])),
            yaxis=dict(title="Questions", tickfont=dict(size=11, color=_c["text_muted"])),
            legend=dict(font=dict(size=11)),
            height=300,
            margin=dict(l=0, r=0, t=32, b=0),
        ))
        st.plotly_chart(fig, width="stretch", theme=None)

    # ── Actions ───────────────────────────────────────────────────────
    st.markdown('<div style="height:0.25rem"></div>', unsafe_allow_html=True)
    col_new, col_home = st.columns(2)
    if plan_after is not None:
        new_label = "Keep going →" if plan_after.done_for_today else "Continue today’s plan →"
    else:
        new_label = "↺  New Session"
    if col_new.button(new_label, type="primary", use_container_width=True):
        _reset_practice()
        st.rerun()
    if col_home.button("🏠  Go to Home", use_container_width=True):
        st.switch_page("app.py")
