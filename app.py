"""
app.py — Streamlit entry point for the German Language Learning app.

Uses explicit st.navigation() so Streamlit never auto-discovers pages/utils.py
or pages/_utils.py, eliminating the duplicate-slug conflict.

Run with:
    micromamba run -n language_learning_env streamlit run app.py
"""

from __future__ import annotations

import streamlit as st

# ---------------------------------------------------------------------------
# Page config — must be the very first Streamlit call
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="German Learning",
    page_icon="🇩🇪",
    layout="wide",
    initial_sidebar_state="expanded",
)

from ui_utils import render_sidebar  # noqa: E402

# Sidebar renders once here in the shell → appears on every page automatically
render_sidebar()

# ---------------------------------------------------------------------------
# Home page
# ---------------------------------------------------------------------------

def home_page() -> None:
    from datetime import datetime, timezone
    from pathlib import Path
    from html import escape
    from ui_utils import fmt_xp, get_db_path, get_language, language_name, load_engagement
    from german_pipeline import daily, storage
    from german_pipeline import streak as streak_mod

    # ── CSS ──────────────────────────────────────────────────────────────────
    st.markdown("""
<style>
/* ── Hero banner ──────────────────────────────────────────────────── */
.home-hero {
    background: linear-gradient(135deg, #1a365d 0%, #2b6cb0 60%, #3182CE 100%);
    border-radius: 12px;
    padding: 1.8rem 2rem 1.6rem;
    margin-bottom: 1.5rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
}
.hero-left { display: flex; align-items: center; gap: 1.1rem; }
.hero-flag { font-size: 2.6rem; line-height: 1; }
.hero-title {
    font-size: 1.7rem;
    font-weight: 800;
    color: #fff;
    letter-spacing: -0.01em;
    line-height: 1.15;
}
.hero-sub {
    font-size: 0.8rem;
    color: rgba(255,255,255,0.55);
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin-top: 0.25rem;
}
.hero-date {
    text-align: right;
    color: rgba(255,255,255,0.4);
    font-size: 0.8rem;
    line-height: 1.6;
}
/* ── Stat cards ───────────────────────────────────────────────────── */
.stat-card {
    background: var(--secondary-background-color);
    border: 1.5px solid rgba(128,128,128,0.40);
    border-radius: 10px;
    padding: 0.9rem 1rem 0.75rem;
    text-align: center;
}
.stat-card .sc-num {
    font-size: 2rem;
    font-weight: 800;
    line-height: 1;
    color: var(--text-color);
}
.stat-card .sc-lbl {
    font-size: 0.65rem;
    font-weight: 700;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: color-mix(in srgb, var(--text-color) 38%, transparent);
    margin-top: 0.3rem;
}
.stat-card .sc-sub {
    font-size: 0.72rem;
    color: color-mix(in srgb, var(--text-color) 30%, transparent);
    margin-top: 0.15rem;
}
/* ── Workflow stepper ─────────────────────────────────────────────── */
.stepper {
    display: flex;
    align-items: flex-start;
    gap: 0;
    margin: 0.5rem 0 0.25rem;
}
.step {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    position: relative;
}
.step:not(:last-child)::after {
    content: '';
    position: absolute;
    top: 14px;
    left: calc(50% + 14px);
    right: calc(-50% + 14px);
    height: 2px;
    background: color-mix(in srgb, var(--text-color) 10%, transparent);
}
.step:not(:last-child).step-done::after {
    background: rgba(72,187,120,0.5);
}
.step-circle {
    width: 28px; height: 28px;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 0.75rem;
    font-weight: 700;
    border: 2px solid color-mix(in srgb, var(--text-color) 15%, transparent);
    color: color-mix(in srgb, var(--text-color) 35%, transparent);
    background: color-mix(in srgb, var(--text-color) 4%, transparent);
    flex-shrink: 0;
    z-index: 1;
}
.step-circle.done {
    background: rgba(72,187,120,0.2);
    border-color: rgba(72,187,120,0.6);
    color: #68D391;
}
.step-circle.active {
    background: rgba(49,130,206,0.2);
    border-color: rgba(49,130,206,0.7);
    color: #63B3ED;
}
.step-text {
    font-size: 0.7rem;
    color: color-mix(in srgb, var(--text-color) 35%, transparent);
    margin-top: 0.4rem;
    text-align: center;
    line-height: 1.3;
}
.step-text.done  { color: #68D391; }
.step-text.active { color: #63B3ED; font-weight: 600; }
/* ── Section label ────────────────────────────────────────────────── */
.section-lbl {
    font-size: 0.65rem;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: color-mix(in srgb, var(--text-color) 30%, transparent);
    margin: 1.5rem 0 0.75rem;
    display: flex;
    align-items: center;
    gap: 0.5rem;
}
.section-lbl::after {
    content: '';
    flex: 1;
    height: 1px;
    background: color-mix(in srgb, var(--text-color) 7%, transparent);
}
/* ── Nav cards ────────────────────────────────────────────────────── */
.nav-card-icon { font-size: 1.6rem; line-height: 1; margin-bottom: 0.4rem; }
.nav-card-title {
    font-size: 0.95rem;
    font-weight: 700;
    color: var(--text-color);
    margin-bottom: 0.25rem;
}
.nav-card-desc {
    font-size: 0.77rem;
    color: color-mix(in srgb, var(--text-color) 38%, transparent);
    line-height: 1.45;
    min-height: 2.5rem;
}
</style>
""", unsafe_allow_html=True)

    # ── Hero banner ───────────────────────────────────────────────────────
    today = datetime.now(timezone.utc)
    day_str  = today.strftime("%A")
    date_str = today.strftime("%d %B %Y")

    st.markdown(f"""
<div class="home-hero">
  <div class="hero-left">
    <div class="hero-flag">🇩🇪</div>
    <div>
      <div class="hero-title">German Language Learning</div>
      <div class="hero-sub">Vocabulary · Practice · Progress</div>
    </div>
  </div>
  <div class="hero-date">
    <div style="font-size:1rem;color:rgba(255,255,255,0.7);font-weight:600;">{day_str}</div>
    <div>{date_str}</div>
  </div>
</div>
""", unsafe_allow_html=True)

    # ── Live DB stats ─────────────────────────────────────────────────────
    db_path  = get_db_path()
    db_exists = Path(db_path).exists()

    lang = get_language()
    vocab_count  = "—"
    attempt_count = "—"
    accuracy_str  = "—"
    last_str      = "—"
    schedule      = None
    plan          = None
    engagement    = None
    db_ok = False

    if db_exists:
        try:
            con = storage.connect(db_path)
            try:
                # The sidebar's language (issue #103), all sources.
                lfrag, lparams, _ = storage.vocab_filter(con, None, None, False, lang)
                vocab_count   = con.execute(f"SELECT COUNT(*) FROM vocab_items v WHERE {lfrag}",
                                            lparams).fetchone()[0]
                attempt_count, acc_row, last_ts = con.execute(
                    "SELECT COUNT(*), AVG(a.is_correct), MAX(a.ts) FROM attempts a "
                    f"JOIN vocab_items v ON v.id = a.vocab_id WHERE {lfrag}", lparams).fetchone()
                schedule      = storage.query_review_schedule(con, language=lang)   # all sources
                plan          = (daily.today_plan(con, language=lang)
                                 if schedule is not None else None)
                # Streak, XP and goal (#81) need schema v4; Practice migrates.
                if storage.schema_version(con) >= 4:
                    engagement = load_engagement(con, language=lang)
            finally:
                con.close()
            accuracy_str = f"{acc_row * 100:.0f}%" if acc_row is not None else "—"
            last_str     = last_ts[:10] if last_ts else "never"
            db_ok = True
        except Exception:
            pass

    s1, s2, s3, s4 = st.columns(4)

    def _stat_card(col, num, label, sub=""):
        col.markdown(
            f'<div class="stat-card">'
            f'<div class="sc-num">{num}</div>'
            f'<div class="sc-lbl">{label}</div>'
            f'<div class="sc-sub">{sub if sub else "&nbsp;"}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )

    _stat_card(s1, vocab_count,   "Vocabulary",   f"{language_name(lang)} words")
    _stat_card(s2, attempt_count, "Attempts",     "drills answered")
    _stat_card(s3, accuracy_str,  "Accuracy",     "all time")
    _stat_card(s4, last_str,      "Last Practice","")

    # ── Today's plan (issues #31, #59) ────────────────────────────────────
    # A doable amount per day, never the size of the backlog.
    if plan is not None:
        st.markdown(f'<div class="section-lbl">Today’s plan · {language_name(lang)} · all sources</div>',
                    unsafe_allow_html=True)
        next_week = sum(n for _, n in plan.forecast[1:])
        r1, r2, r3 = st.columns(3)
        if plan.done_for_today:
            plan_sub = "done for today 🎉"
        elif plan.welcome_back:
            plan_sub = "welcome back · a gentle restart"
        else:
            plan_sub = f"{plan.reviews_left} to review · {plan.new_left} new"
        _stat_card(r1, plan.planned_today,
                   "Today’s plan", plan_sub)
        _stat_card(r2, f"{plan.done_today} / {plan.planned_today}", "Done today",
                   "keep going is optional" if plan.done_for_today else "")
        _stat_card(r3, next_week, "Coming up this week",
                   f"at {plan.goal} reviews a day · see Stats")

    # ── Streak, XP and daily goal (issues #11, #12, #35, #81) ─────────────
    # Same numbers as the phone app and `cli.py goal`.
    if engagement is not None:
        e = engagement
        st.markdown('<div class="section-lbl">Streak &amp; progress</div>',
                    unsafe_allow_html=True)
        e1, e2, e3 = st.columns(3)
        s = e.streak
        _stat_card(e1, f"🔥 {s.current}", "Day streak",
                   f"longest {s.longest} day{'s' if s.longest != 1 else ''}"
                   if s.longest > s.current else
                   ("your longest yet" if s.current >= 2 else ""))
        p = e.progress
        _stat_card(e2, f"Level {p.level}", f"{fmt_xp(p.total)} XP",
                   f"{fmt_xp(p.to_next)} XP to Level {p.level + 1}"
                   + (f" · +{fmt_xp(p.today)} today" if p.today else ""))
        g = e.goal
        _stat_card(e3, f"🎯 {g.done} / {g.goal}",
                   "Daily goal met" if g.met else "Daily goal",
                   f"🧊 {escape(e.freeze_text)}")
        st.markdown(
            f'<div style="font-size:0.85rem;margin-top:0.5rem;opacity:0.75;">'
            f'🔥 {escape(streak_mod.message(s))}</div>',
            unsafe_allow_html=True,
        )

    # ── Workflow stepper ──────────────────────────────────────────────────
    st.markdown(
        '<div class="section-lbl">Workflow</div>',
        unsafe_allow_html=True,
    )

    step_db       = db_exists
    step_vocab    = isinstance(vocab_count, int) and vocab_count > 0
    step_practice = isinstance(attempt_count, int) and attempt_count > 0

    def _step(label: str, done: bool, active: bool) -> str:
        circle_cls = "done" if done else ("active" if active else "")
        text_cls   = "done" if done else ("active" if active else "")
        icon       = "✓" if done else ("→" if active else label[0])
        return (
            f'<div class="step{" step-done" if done else ""}">'
            f'<div class="step-circle {circle_cls}">{icon}</div>'
            f'<div class="step-text {text_cls}">{label}</div>'
            f'</div>'
        )

    st.markdown(
        '<div class="stepper">'
        + _step("Initialise DB",     done=step_db,       active=not step_db)
        + _step("Import vocabulary", done=step_vocab,    active=step_db and not step_vocab)
        + _step("Practice",          done=step_practice, active=step_vocab and not step_practice)
        + _step("Review stats",      done=False,         active=step_practice)
        + '</div>',
        unsafe_allow_html=True,
    )

    # ── Nav cards ─────────────────────────────────────────────────────────
    st.markdown(
        '<div class="section-lbl">Pages</div>',
        unsafe_allow_html=True,
    )

    pages = [
        ("📝", "Vocab Export",  "Paste German words → GPT enrichment → Anki TSV download.",        "pages/1_Vocab_Export.py"),
        ("📥", "Import",        "Upload a vocab file and add it to the practice database.",            "pages/2_Import.py"),
        ("🎓", "Practice",      "Interactive drill sessions — translate, articles, cloze, MCQ.",       "pages/3_Practice.py"),
        ("📊", "Stats",         "Accuracy trends, performance heatmaps, and vocabulary analytics.",    "pages/4_Stats.py"),
        ("📋", "Report",        "Worst-performing items with breakdown by drill type.",                "pages/5_Report.py"),
        ("📦", "Export Pack",   "Generate a focused study pack from your weakest-scored items.",       "pages/6_Export_Pack.py"),
        ("🤖", "AI Agent",     "Chat with an AI assistant about your German vocabulary and progress.", "pages/7_AI_Agent.py"),
        ("💡", "Explainers",  "Interactive grammar widgets — start with Konjunktiv II.",              "pages/8_Explainers.py"),
        ("💬", "Chat Import", "Paste a tutor chat → auto-sorted, deduped, enriched into your DB.",    "pages/9_Chat_Import.py"),
    ]

    row1, row2, row3 = pages[:3], pages[3:6], pages[6:]

    for row in (row1, row2, row3):
        cols = st.columns(3, gap="medium")
        for col, (icon, title, desc, path) in zip(cols, row):
            with col:
                with st.container(border=True):
                    st.markdown(
                        f'<div class="nav-card-icon">{icon}</div>'
                        f'<div class="nav-card-title">{title}</div>'
                        f'<div class="nav-card-desc">{desc}</div>',
                        unsafe_allow_html=True,
                    )
                    st.markdown('<div style="height:0.5rem"></div>', unsafe_allow_html=True)
                    if st.button(f"Open {title} →", key=f"nav_{path}", use_container_width=True):
                        st.switch_page(path)

# ---------------------------------------------------------------------------
# Explicit navigation — bypasses auto-discovery of utils.py / _utils.py
# ---------------------------------------------------------------------------

pg = st.navigation([
    st.Page(home_page,                   title="Home",         icon="🏠", default=True),
    st.Page("pages/1_Vocab_Export.py",   title="Vocab Export", icon="📝"),
    st.Page("pages/2_Import.py",         title="Import",       icon="📥"),
    st.Page("pages/3_Practice.py",       title="Practice",     icon="🎓"),
    st.Page("pages/4_Stats.py",          title="Stats",        icon="📊"),
    st.Page("pages/5_Report.py",         title="Report",       icon="📋"),
    st.Page("pages/6_Export_Pack.py",    title="Export Pack",  icon="📦"),
    st.Page("pages/7_AI_Agent.py",     title="AI Agent",     icon="🤖"),
    st.Page("pages/8_Explainers.py",  title="Explainers",  icon="💡"),
    st.Page("pages/9_Chat_Import.py", title="Chat Import", icon="💬"),
])

pg.run()
