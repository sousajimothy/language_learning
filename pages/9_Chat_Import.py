"""
pages/9_Chat_Import.py — Paste a tutor chat (e.g. from Teams), let the tool sort
out what is worth learning, review it, then enrich and save it to the practice DB.

Logic lives in german_pipeline.chat_import; this page is only the UI.
"""

from __future__ import annotations

import copy
import os
from datetime import date

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from german_pipeline import chat_import as ci
from german_pipeline import ingest_export
from src.vocab_export_core import get_vocabulary_data
from ui_utils import get_db_path, open_db

load_dotenv()

st.markdown("""
<style>
.step-label {
    font-size: 0.65rem; font-weight: 700; letter-spacing: 0.12em; text-transform: uppercase;
    color: color-mix(in srgb, var(--text-color) 35%, transparent); margin: 1.2rem 0 0.4rem;
}
.kind-strip { display: flex; flex-wrap: wrap; gap: 0.4rem; margin: 0.3rem 0 0.8rem; }
.kind-chip {
    font-size: 0.78rem; font-weight: 600; padding: 0.2rem 0.6rem; border-radius: 999px;
    border: 1px solid color-mix(in srgb, var(--text-color) 15%, transparent);
}
.kind-chip.learn { border-color: #38A169; color: #38A169; }
.kind-chip b { margin-left: 0.25rem; }
</style>
""", unsafe_allow_html=True)

st.markdown("## Chat Import")
st.caption(
    "Paste messages copied from your tutor chat. Timestamps, names and “Edited” markers are removed, "
    "then each line is sorted (word, phrase, correction, definition, homework, chit-chat…). "
    "You review the result before anything is saved."
)

SS = st.session_state
SS.setdefault("ci_items", None)
SS.setdefault("ci_rows", None)
SS.setdefault("ci_result", None)


def _reset() -> None:
    for k in ("ci_items", "ci_rows", "ci_result"):
        SS[k] = None
    for k in ("ci_editor", "ci_preview"):  # drop stored edits from a previous import
        SS.pop(k, None)


# ── Step 1: paste ─────────────────────────────────────────────────────────────
st.markdown('<div class="step-label">Step 1 · Paste</div>', unsafe_allow_html=True)
raw = st.text_area(
    "Chat text",
    height=240,
    key="ci_raw",
    placeholder="Select the messages in Teams, copy (Ctrl+C) and paste here…",
    label_visibility="collapsed",
)
c1, c2, c3 = st.columns(3)
tutor = c1.text_input("Tutor's display name", value=os.getenv("CHAT_TUTOR_NAME", ""), key="ci_tutor",
                      help="Lines after this name are treated as the tutor's. Set CHAT_TUTOR_NAME in .env to prefill.")
me = c2.text_input("Your display name", value=os.getenv("CHAT_MY_NAME", ""), key="ci_me",
                   help="Set CHAT_MY_NAME in .env to prefill.")
source_label = c3.text_input("Source label", value=f"teams_{date.today().isoformat()}", key="ci_source",
                             help="Saved as pipeline:<label>, so you can filter by it in Practice / Stats.")

if st.button("Sort messages →", type="primary", disabled=not raw.strip()):
    _reset()
    lines = ci.preclean(raw, me=me, tutor=tutor)
    if not lines:
        st.warning("Nothing left after removing timestamps and names.")
    else:
        with st.spinner(f"Sorting {len(lines)} lines…"):
            try:
                items = ci.triage(lines)
            except Exception as e:  # network / API key problems
                st.error(f"Sorting failed: {e}")
                items = None
        if items is not None:
            con = open_db(get_db_path())
            try:
                ci.mark_duplicates(items, ci.load_existing_terms(con))
            finally:
                con.close()
            SS["ci_items"] = items

# SS["ci_items"] is the untouched triage result. The editor below replays the
# user's edits against it on every rerun, so edits are applied to copies.
items: list[ci.TriageItem] | None = [copy.copy(it) for it in SS["ci_items"]] if SS["ci_items"] else None

# ── Step 2: review ────────────────────────────────────────────────────────────
if items:
    st.markdown('<div class="step-label">Step 2 · Review</div>', unsafe_allow_html=True)
    counts = ci.summarize(items)
    chips = "".join(
        f'<span class="kind-chip{" learn" if k in ci.LEARNABLE_KINDS else ""}">{ci.KIND_LABELS[k]}<b>{counts[k]}</b></span>'
        for k in ci.KINDS if counts.get(k)
    )
    n_dup = sum(it.in_db for it in items)
    st.markdown(f'<div class="kind-strip">{chips}</div>', unsafe_allow_html=True)
    st.caption(
        f"{len(items)} lines · {sum(it.learn for it in items)} suggested to add · {n_dup} already in your DB. "
        "Tick or untick **Add**, fix the German, or change the kind."
    )

    label_to_kind = {v: k for k, v in ci.KIND_LABELS.items()}
    speaker_label = {"tutor": "Tutor", "me": "Me"}
    df = pd.DataFrame([{
        "Add": it.learn,
        "German (to learn)": it.german,
        "Kind": ci.KIND_LABELS[it.kind],
        "Note": it.note,
        "Original line": it.line,
        "From": speaker_label.get(it.speaker, "?"),
        "Status": f"In DB: {it.db_match}" if it.in_db else "New",
    } for it in items])

    edited = st.data_editor(
        df,
        key="ci_editor",
        hide_index=True,
        width="stretch",
        height=min(42 + 35 * len(df), 620),
        column_config={
            "Add": st.column_config.CheckboxColumn(width="small"),
            "German (to learn)": st.column_config.TextColumn(width="large"),
            "Kind": st.column_config.SelectboxColumn(options=list(ci.KIND_LABELS.values()), width="medium", required=True),
            "Note": st.column_config.TextColumn(width="medium"),
            "Original line": st.column_config.TextColumn(disabled=True, width="large"),
            "From": st.column_config.TextColumn(disabled=True, width="small"),
            "Status": st.column_config.TextColumn(disabled=True, width="medium"),
        },
    )

    # Apply edits back onto the items.
    for it, (_, row) in zip(items, edited.iterrows()):
        it.learn = bool(row["Add"])
        it.german = str(row["German (to learn)"] or "").strip()
        it.kind = label_to_kind.get(row["Kind"], it.kind)
        it.note = str(row["Note"] or "").strip()

    approved = [it for it in items if it.learn and it.german]
    b1, b2 = st.columns([1, 3])
    if b1.button(f"Enrich {len(approved)} items →", type="primary", disabled=not approved):
        SS["ci_result"] = None
        SS.pop("ci_preview", None)
        with st.spinner("Adding translations, articles and notes…"):
            try:
                enriched = get_vocabulary_data([it.german for it in approved]) or []
                SS["ci_rows"] = ci.build_rows(approved, enriched)
            except Exception as e:
                st.error(f"Enrichment failed: {e}")
    b2.button("Start over", on_click=_reset)

# ── Step 3: confirm + save ────────────────────────────────────────────────────
rows = SS["ci_rows"]
if items and rows:
    st.markdown('<div class="step-label">Step 3 · Check and save</div>', unsafe_allow_html=True)
    preview = st.data_editor(
        pd.DataFrame(rows).rename(columns={
            "de": "Deutsch", "de_mit_artikel": "Mit Artikel", "en": "English", "af": "Afrikaans", "notes": "Notes",
        }),
        key="ci_preview",
        hide_index=True,
        width="stretch",
        num_rows="dynamic",
    )
    if st.button(f"Save {len(preview)} to practice DB", type="primary", disabled=not source_label.strip()):
        final_rows = [{
            "de": r["Deutsch"], "de_mit_artikel": r["Mit Artikel"], "en": r["English"],
            "af": r["Afrikaans"], "notes": r["Notes"],
        } for _, r in preview.iterrows() if str(r["Deutsch"] or "").strip()]
        con = open_db(get_db_path())
        try:
            full_source = f"pipeline:{source_label.strip()}"
            inserted, updated = ingest_export.upsert_vocab_items(con, final_rows, full_source)
            con.commit()
            SS["ci_result"] = (full_source, inserted, updated)
        except Exception as e:
            st.error(f"Save failed: {e}")
        finally:
            con.close()

if SS["ci_result"]:
    src, ins, upd = SS["ci_result"]
    st.success(f"Saved to **{src}**: {ins} new, {upd} updated. They will show up in Practice.")
    st.button("Import another chat", on_click=_reset)
