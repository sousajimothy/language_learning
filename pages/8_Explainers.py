"""
Explainers — Interactive grammar widgets.

Shows the explainer pages from ``german_pipeline/explainers/`` (issue #42):
the same files the phone app serves at ``/app/explainers/<slug>``, so there
is one copy of each.  The exercises that follow an explainer are practised
on the phone (or come back in Practice once answered).

Topics are listed by level and group, as in the phone's Grammar hub (#104);
German only until the language switch (#103).
"""

import streamlit as st
import streamlit.components.v1 as components

from german_pipeline import explainers

# ── Page-scoped CSS ──────────────────────────────────────────────────
st.markdown(
    """
    <style>
    .block-container { padding-top: 2rem; padding-bottom: 1rem; }
    iframe { border: none !important; }
    </style>
    """,
    unsafe_allow_html=True,
)

available = explainers.all_explainers("de")
if not available:
    st.info("No explainers found in german_pipeline/explainers/de/.")
    st.stop()

titles = {f"{e.level} · {e.group} · {e.title}": e for e in available}
choice = st.selectbox("Explainer", list(titles), label_visibility="collapsed") if len(titles) > 1 \
    else next(iter(titles))
exp = titles[choice]

st.markdown(f"## {exp.title} — Interactive Explorer")
st.caption(f"{exp.summary}  The {len(exp.exercises)} exercises that go with it are on the phone "
           "(Grammar → topic → Practise); once answered they come back in your reviews.")

# The phone-only parts (back link, title, Practise button) hide in embed mode.
page = exp.page.read_text(encoding="utf-8").replace("<html lang=\"en\">",
                                                    "<html lang=\"en\" data-embed>", 1)
components.html(page, height=900, scrolling=True)
