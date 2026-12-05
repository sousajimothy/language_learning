"""
ui_utils.py — Shared utilities and sidebar renderer for all Streamlit pages.

Lives at the project root (NOT inside pages/) so Streamlit never treats it
as a navigation page.
"""

from __future__ import annotations

import html
import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import streamlit as st

from german_pipeline import drills, languages, srs, storage
from german_pipeline import goals as goals_mod
from german_pipeline import streak as streak_mod
from german_pipeline import xp as xp_mod

# Default DB path: $GERMAN_PIPELINE_DB (set in the Pi's container, issue #72)
# or output/german.db, as for the API and the CLI.
DEFAULT_DB = Path(os.environ.get("GERMAN_PIPELINE_DB") or "output/german.db")

# The sidebar's language filter (issue #103): its st.session_state key.
LANGUAGE_KEY = "language"

# Maps mode string → allowed_types set for drills.pick_drill_with_pool
MODE_ALLOWED_TYPES: dict[str, set[str] | None] = drills.MODE_ALLOWED_TYPES


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def cutoff_iso(days: int) -> str:
    """Return an ISO-8601 UTC cutoff timestamp *days* ago."""
    return (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).replace(microsecond=0).isoformat()


def get_db_path() -> str:
    """Return the DB path from session state, falling back to the default."""
    return st.session_state.get("db_path", str(DEFAULT_DB))


def open_db(db_path: str | None = None) -> sqlite3.Connection:
    """Open and return a SQLite connection to the practice DB."""
    path = db_path or get_db_path()
    return storage.connect(path)


def list_sources(con: sqlite3.Connection) -> list[str]:
    """Return all distinct source labels in vocab_items, sorted."""
    rows = con.execute(
        "SELECT DISTINCT source FROM vocab_items ORDER BY source"
    ).fetchall()
    return [r[0] for r in rows]


def auto_resolve_source(
    con: sqlite3.Connection,
    source: str | None,
    source_prefix: str | None,
    language: str | None = None,
) -> tuple[str | None, str | None]:
    """Auto-select the latest pipeline source when no filter is given
    (of *language*'s sources when it is given, issue #103)."""
    if source is None and source_prefix is None:
        latest = storage.get_latest_pipeline_source(con, language)
        if latest is None:
            raise ValueError(
                "No pipeline sources found in DB. "
                "Import a vocabulary file first."
            )
        if storage.count_vocab_for_source(con, latest) == 0:
            return None, "pipeline:"
        return latest, None
    return source, source_prefix


def fmt_rate(rate: float) -> str:
    """Format 0.0–1.0 as a whole-percent string: '68%'."""
    return f"{rate * 100:.0f}%"


def fmt_ts(ts: str | None) -> str:
    """Format an ISO timestamp as YYYY-MM-DD, or '—' if None."""
    return ts[:10] if ts else "—"


# ---------------------------------------------------------------------------
# Streak, XP, daily goal and streak freezes (issues #11, #12, #35, #81)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Engagement:
    """Everything the pages show about streak, XP and the daily goal.

    Same engine calls as ``GET /queue`` and ``cli.py goal``, so the numbers
    match the phone app and the CLI.  All sources (the goal is per day).
    """

    streak: streak_mod.Streak
    progress: xp_mod.Progress
    goal: goals_mod.GoalStatus

    @property
    def freeze_text(self) -> str:
        return streak_mod.freeze_message(self.streak)


def load_engagement(con: sqlite3.Connection, *, today: date | None = None,
                    language: str = languages.DEFAULT) -> Engagement:
    """Streak, XP (shared) and today's goal in *language*.  Reads only (the
    DB must be migrated)."""
    today = today or srs.today()
    return Engagement(
        streak=streak_mod.get_streak(con, today=today),
        progress=xp_mod.get_progress(con, today=today),
        goal=goals_mod.status(con, today=today, language=language),
    )


# ---------------------------------------------------------------------------
# Language filter (issue #103)
# ---------------------------------------------------------------------------

def get_language() -> str:
    """The language picked in the sidebar; German until one is picked."""
    code = st.session_state.get(LANGUAGE_KEY, languages.DEFAULT)
    return code if code in languages.codes() else languages.DEFAULT


def language_name(code: str | None = None) -> str:
    """'German', 'French': the English name of *code* (default: the sidebar's)."""
    return languages.get(code or get_language()).name


def render_language_filter() -> None:
    """The sidebar's language select box: Home, Practice and Stats follow it."""
    codes = languages.codes()
    if st.session_state.get(LANGUAGE_KEY) not in codes:
        st.session_state[LANGUAGE_KEY] = languages.DEFAULT
    st.sidebar.selectbox(
        "Language", codes, key=LANGUAGE_KEY,
        format_func=lambda c: f"{languages.get(c).native_name} ({languages.get(c).name})",
        help="The language of Home, Practice and Stats: its plan, daily goal, "
             "words and answers. The streak and XP are shared.")


def fmt_xp(n: int) -> str:
    """1840 -> '1 840' (same grouping as the CLI)."""
    return f"{n:,}".replace(",", " ")


def goal_text(g: goals_mod.GoalStatus) -> str:
    """'Daily goal: 12 / 20 today' or 'Daily goal met: 20 / 20 today'."""
    return f"Daily goal{' met' if g.met else ''}: {g.done} / {g.goal} today"


def level_text(p: xp_mod.Progress) -> str:
    """'Level 2 · 1 154 XP · 346 XP to Level 3'."""
    return (f"Level {p.level} · {fmt_xp(p.total)} XP · "
            f"{fmt_xp(p.to_next)} XP to Level {p.level + 1}")


def engagement_note_html(e: Engagement) -> str:
    """Three short lines: streak, daily goal with freezes, level.

    Wording comes from the engine (``streak.message``, never about a lost
    streak); no red, no counts of what was not done.
    """
    lines = [
        f"🔥 {html.escape(streak_mod.message(e.streak))}",
        f"🎯 <b>{html.escape(goal_text(e.goal))}</b> · 🧊 {html.escape(e.freeze_text)}",
        f"🏅 {html.escape(level_text(e.progress))}"
        + (f" · +{fmt_xp(e.progress.today)} XP today" if e.progress.today else ""),
    ]
    return "<br>".join(lines)


# ---------------------------------------------------------------------------
# Plotly theme helpers — single source of truth for all chart colours
# ---------------------------------------------------------------------------

def get_plotly_colors() -> dict:
    """Return a colour palette keyed to the active Streamlit theme.

    Reads ``st.context.theme.type`` at Python render time.  When the user
    toggles the theme via the 3-dot menu, Streamlit re-runs the script and
    this function returns the correct palette for the new theme — no CSS
    hacks or JavaScript needed.

    Call once per page render and pass the result to every
    ``build_plotly_layout()`` call so all charts on the page share one
    palette dict.
    """
    try:
        is_dark = st.context.theme.type == "dark"
    except Exception:
        is_dark = None  # context unavailable — use neutral fallback

    if is_dark is None:
        # Cannot determine theme; return a neutral mid-contrast palette
        # that is at least partially legible on both backgrounds.
        return dict(
            text         = "rgba(128,128,128,0.95)",
            text_muted   = "rgba(128,128,128,0.70)",
            grid         = "rgba(128,128,128,0.12)",
            zeroline     = "rgba(128,128,128,0.20)",
            hover_bg     = "#E2E8F0",
            hover_border = "rgba(128,128,128,0.20)",
            hover_text   = "rgba(50,50,50,0.90)",
        )

    if is_dark:
        return dict(
            text         = "rgba(250,250,250,0.85)",
            text_muted   = "rgba(250,250,250,0.55)",
            grid         = "rgba(255,255,255,0.08)",
            zeroline     = "rgba(255,255,255,0.15)",
            hover_bg     = "#1A202C",
            hover_border = "rgba(255,255,255,0.15)",
            hover_text   = "rgba(255,255,255,0.85)",
        )
    return dict(
        text         = "rgba(26,32,44,0.85)",
        text_muted   = "rgba(26,32,44,0.60)",
        grid         = "rgba(0,0,0,0.08)",
        zeroline     = "rgba(0,0,0,0.18)",
        hover_bg     = "#EDF2F7",
        hover_border = "rgba(0,0,0,0.15)",
        hover_text   = "rgba(26,32,44,0.85)",
    )


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge *override* into *base*; override wins on conflicts."""
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def build_plotly_layout(c: dict | None = None, **overrides) -> dict:
    """Return a complete, theme-correct Plotly layout dict.

    Args:
        c: Colour palette from :func:`get_plotly_colors`.  Fetched
           automatically when omitted, but callers that create multiple
           figures should pass the same palette to avoid repeated context
           lookups.
        **overrides: Any layout key that should differ from the base (e.g.
           ``height=300``, ``barmode="stack"``).  Dict values are
           *deep-merged* so that nested theme colours (e.g.
           ``xaxis.tickfont.color``) are preserved when callers only
           override sibling keys like ``tickfont.size``.
    """
    if c is None:
        c = get_plotly_colors()

    base: dict = dict(
        paper_bgcolor      = "rgba(0,0,0,0)",
        plot_bgcolor       = "rgba(0,0,0,0)",
        font               = dict(color=c["text"]),
        xaxis = dict(
            zeroline   = False,
            gridcolor  = c["grid"],
            tickfont   = dict(color=c["text_muted"]),
            title      = dict(font=dict(color=c["text_muted"])),
            automargin = True,
        ),
        yaxis = dict(
            zeroline   = False,
            gridcolor  = c["grid"],
            tickfont   = dict(color=c["text_muted"]),
            title      = dict(font=dict(color=c["text_muted"])),
            automargin = True,
        ),
        legend = dict(
            orientation = "h",
            yanchor     = "bottom", y=1.02,
            xanchor     = "right",  x=1,
            bgcolor     = "rgba(0,0,0,0)",
            borderwidth = 0,
            font        = dict(color=c["text_muted"]),
        ),
        hoverlabel = dict(
            bgcolor     = c["hover_bg"],
            bordercolor = c["hover_border"],
            font        = dict(color=c["hover_text"], size=12),
        ),
        margin             = dict(l=8, r=8, t=36, b=8),
        annotationdefaults = dict(font=dict(color=c["text"])),
    )

    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            base[k] = _deep_merge(base[k], v)
        else:
            base[k] = v

    return base


# ---------------------------------------------------------------------------
# Sidebar renderer — call once per page, right after st.set_page_config
# ---------------------------------------------------------------------------

def render_sidebar() -> None:
    """Inject global CSS and render the consistent sidebar on every page."""

    # ── Global CSS ──────────────────────────────────────────────────────────
    st.markdown("""
<style>
/* ── Theme-adaptive shorthand ──────────────────────────────────
   color-mix() lets us derive muted tints from Streamlit's own
   --text-color, so every shade auto-flips between dark & light. */

/* Nav container */
[data-testid="stSidebarNav"] {
    padding-top: 0.25rem;
    padding-bottom: 0.5rem;
}
/* Each nav link */
[data-testid="stSidebarNavLink"] {
    border-radius: 6px;
    padding: 0.45rem 0.9rem;
    margin: 2px 6px;
    transition: background 0.15s ease, border-left 0.1s ease;
    border-left: 3px solid transparent;
    font-size: 0.9rem;
    letter-spacing: 0.01em;
}
/* Hover */
[data-testid="stSidebarNavLink"]:hover {
    background: color-mix(in srgb, var(--text-color) 7%, transparent);
    border-left: 3px solid rgba(49, 130, 206, 0.5);
}
/* Active / selected page */
[data-testid="stSidebarNavLink"][aria-selected="true"] {
    background: rgba(49, 130, 206, 0.18);
    border-left: 3px solid #3182CE;
    font-weight: 600;
}
/* Remove top padding from sidebar */
[data-testid="stSidebar"] > div:first-child {
    padding-top: 0;
}

/* ── Sliders — refined, modern look ─────────────────────── */

/* Label: uppercase, muted, consistent with section labels */
[data-testid="stSlider"] label {
    font-size: 0.72rem !important;
    font-weight: 600 !important;
    color: color-mix(in srgb, var(--text-color) 38%, transparent) !important;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    margin-bottom: 0.3rem !important;
}

/* Track container: slim it down */
[data-testid="stSlider"] [data-baseweb="slider"] > div:first-child {
    height: 3px !important;
    border-radius: 3px !important;
    top: 50% !important;
}
/* Track background (unfilled) */
[data-testid="stSlider"] [data-baseweb="slider"] > div:first-child > div:first-child {
    height: 3px !important;
    background: color-mix(in srgb, var(--text-color) 12%, transparent) !important;
    border-radius: 3px !important;
}
/* Filled portion of track */
[data-testid="stSlider"] [data-baseweb="slider"] > div:first-child > div:first-child > div {
    background: #3182CE !important;
    border-radius: 3px !important;
}

/* Thumb: crisp circle with glow */
[data-testid="stSlider"] [role="slider"] {
    background: #ffffff !important;
    border: 2.5px solid #3182CE !important;
    border-radius: 50% !important;
    width: 18px !important;
    height: 18px !important;
    box-shadow:
        0 1px 5px rgba(0,0,0,0.35),
        0 0 0 3px rgba(49,130,206,0.15) !important;
    transition: box-shadow 0.15s ease !important;
    cursor: grab !important;
    outline: none !important;
}
[data-testid="stSlider"] [role="slider"]:hover {
    box-shadow:
        0 2px 10px rgba(0,0,0,0.4),
        0 0 0 6px rgba(49,130,206,0.28) !important;
}
[data-testid="stSlider"] [role="slider"]:active {
    cursor: grabbing !important;
    box-shadow:
        0 1px 5px rgba(0,0,0,0.35),
        0 0 0 4px rgba(49,130,206,0.45) !important;
}

/* Value bubble — themed bg + text so it adapts to both modes */
[data-testid="stThumbValue"],
[data-testid="stThumbValue"] > div,
[data-testid="stThumbValue"] span,
[data-testid="stThumbValue"] * {
    background: var(--secondary-background-color) !important;
    border: 1px solid rgba(49,130,206,0.4) !important;
    border-radius: 5px !important;
    color: var(--text-color) !important;
    font-size: 0.72rem !important;
    font-weight: 800 !important;
    letter-spacing: 0.03em !important;
    padding: 0.1rem 0.5rem !important;
    box-shadow: 0 2px 6px rgba(0,0,0,0.18) !important;
}
[data-testid="stSlider"] [role="tooltip"],
[data-testid="stSlider"] [role="tooltip"] * {
    color: var(--text-color) !important;
    font-weight: 800 !important;
    background: var(--secondary-background-color) !important;
    border: 1px solid rgba(49,130,206,0.4) !important;
    border-radius: 5px !important;
    font-size: 0.72rem !important;
}

/* Min / max tick labels */
[data-testid="stTickBar"] {
    color: color-mix(in srgb, var(--text-color) 22%, transparent) !important;
    font-size: 0.65rem !important;
    padding-top: 0.3rem !important;
}

/* ── Page title headings (##) — match Home hero boldness ────── */
[data-testid="stMainBlockContainer"] h2,
[data-testid="stVerticalBlock"] h2 {
    font-weight: 800 !important;
    color: var(--text-color) !important;
    letter-spacing: -0.015em !important;
    line-height: 1.2 !important;
}

/* ── Sidebar DB status card ────────────────────────────────── */
.db-status-card {
    background: var(--secondary-background-color);
    border: 1px solid color-mix(in srgb, var(--text-color) 18%, transparent);
    border-radius: 8px;
    padding: 0.7rem 0.9rem;
    margin: 0 0.1rem 0.6rem;
    font-size: 0.82rem;
}
.db-status-row {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    margin-bottom: 0.5rem;
}
.db-status-dot {
    width: 8px; height: 8px;
    border-radius: 50%;
    display: inline-block;
    flex-shrink: 0;
}
.db-status-name { font-weight: 600; color: var(--text-color); }
.db-stats-grid {
    display: grid;
    grid-template-columns: 1fr 1fr 1fr;
    gap: 0.3rem;
    text-align: center;
}
.db-stat-lbl {
    color: color-mix(in srgb, var(--text-color) 45%, transparent);
    font-size: 0.68rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
}
.db-stat-val {
    color: var(--text-color);
    font-weight: 700;
    font-size: 1rem;
}
.db-stat-val-sm { font-size: 0.82rem; margin-top: 0.1rem; }


</style>
""", unsafe_allow_html=True)

    # ── Header banner ────────────────────────────────────────────────────────
    st.sidebar.markdown("""
<div style="
    background: linear-gradient(135deg, #1a365d 0%, #2b6cb0 100%);
    border-radius: 8px;
    padding: 1rem 1.1rem 0.9rem;
    margin-bottom: 0.75rem;
    margin-top: -0.5rem;
">
    <div style="font-size:1.6rem; line-height:1;">🇩🇪</div>
    <div style="
        color: #ffffff;
        font-size: 1.05rem;
        font-weight: 700;
        margin-top: 0.35rem;
        letter-spacing: 0.02em;
    ">German Learning</div>
    <div style="
        color: rgba(255,255,255,0.6);
        font-size: 0.72rem;
        margin-top: 0.15rem;
        letter-spacing: 0.03em;
        text-transform: uppercase;
    ">Vocabulary · Practice · Progress</div>
</div>
""", unsafe_allow_html=True)

    render_language_filter()

    # ── DB status card ───────────────────────────────────────────────────────
    db_path = get_db_path()
    db_file = Path(db_path)

    if db_file.exists():
        try:
            con = storage.connect(db_path)
            vocab_count   = con.execute("SELECT COUNT(*) FROM vocab_items").fetchone()[0]
            last_ts       = con.execute("SELECT MAX(ts) FROM attempts").fetchone()[0]
            attempt_count = con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            con.close()
            last_date  = last_ts[:10] if last_ts else "never"
            dot_color  = "#48BB78"
            status_txt = "Connected"
        except Exception:
            vocab_count = attempt_count = "—"
            last_date   = "—"
            dot_color   = "#FC8181"
            status_txt  = "Not initialised"
    else:
        vocab_count = attempt_count = "—"
        last_date   = "—"
        dot_color   = "#A0AEC0"
        status_txt  = "No database"

    st.sidebar.markdown(f"""
<div class="db-status-card">
    <div class="db-status-row">
        <span class="db-status-dot" style="background:{dot_color};"></span>
        <span class="db-status-name">{status_txt}</span>
    </div>
    <div class="db-stats-grid">
        <div>
            <div class="db-stat-lbl">Vocab</div>
            <div class="db-stat-val">{vocab_count}</div>
        </div>
        <div>
            <div class="db-stat-lbl">Attempts</div>
            <div class="db-stat-val">{attempt_count}</div>
        </div>
        <div>
            <div class="db-stat-lbl">Last seen</div>
            <div class="db-stat-val db-stat-val-sm">{last_date}</div>
        </div>
    </div>
</div>
""", unsafe_allow_html=True)

    # ── DB settings expander ─────────────────────────────────────────────────
    with st.sidebar.expander("⚙️ Database settings"):
        db_path_input = st.text_input(
            "Database path",
            value=db_path,
            help="Path to the SQLite practice database.",
            label_visibility="collapsed",
            key="_sidebar_db_path",
        )
        # Persist immediately so other widgets on the page read the updated value
        st.session_state["db_path"] = db_path_input

        if st.button("Initialize DB", key="_sidebar_init_db",
                     help="Create tables if they don't exist yet."):
            try:
                con = storage.connect(db_path_input)
                storage.init_db(con)
                con.close()
                st.success("DB initialised.")
                st.rerun()
            except Exception as e:
                st.error(f"Error: {e}")

    # ── OpenAI settings / connection check ───────────────────────────────────
    with st.sidebar.expander("🔌 OpenAI"):
        from german_pipeline import llm

        st.caption(
            f"Model: `{llm.model_for()}`  \n"
            f"Agent: `{llm.model_for('agent')}` · Titles: `{llm.model_for('fast')}`  \n"
            "Change with OPENAI_MODEL / OPENAI_AGENT_MODEL / OPENAI_FAST_MODEL in .env."
        )
        if st.button("Check OpenAI connection", key="_sidebar_llm_check",
                     help="Sends one tiny request (fractions of a cent)."):
            llm.reset_client()  # pick up a key that was just changed in .env
            with st.spinner("Checking…"):
                res = llm.check_connection()
            (st.success if res["ok"] else st.error)(res["message"])

