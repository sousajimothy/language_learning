"""
src.vocab_export_core
~~~~~~~~~~~~~~~~~~~~~
Core functions for GPT vocabulary enrichment.

Extracted from src/anki_vocab_export.py so they can be imported by the
Streamlit app without triggering module-level side effects (file I/O,
print statements, timestamp generation).

The model and client come from german_pipeline.llm (OPENAI_MODEL in .env).
"""

from __future__ import annotations

from german_pipeline import llm


def clean_text(raw_text: str) -> list[str]:
    """Split a multi-line string into a clean list of phrases."""
    return [line.strip() for line in raw_text.splitlines() if line.strip()]


def get_vocabulary_data(phrases_list: list[str]) -> list[dict] | None:
    """Call the configured OpenAI model to enrich a list of German phrases.

    Returns a list of dicts, each with keys:
        ``deutsch``, ``deutsch_mit_artikel``, ``englisch``, ``afrikaans``,
        ``hinweise``

    Raises ``llm.LLMError`` (a ``RuntimeError``) with a readable message on failure.
    """
    system_prompt = """
    You are an expert German language tutor and data processor. The user will provide a list of German phrases or words.
    Your task is to process each item and return a single JSON object. The JSON object should contain one key, "vocabulary", which is a list of objects.
    Each object in the list must contain the following five keys: "deutsch", "deutsch_mit_artikel", "englisch", "afrikaans", and "hinweise".

    - `deutsch`: The original German phrase.
    - `deutsch_mit_artikel`: If the phrase contains a noun that needs an article, add it (e.g., "Kürbis" -> "der Kürbis"). For full sentences or non-nouns, this can be the same as the "deutsch" field.
    - `englisch`: The English translation.
    - `afrikaans`: The Afrikaans translation.
    - `hinweise`: The part of speech (Wortart), gender (Genus) for nouns, and any other helpful notes.

    Do not include any other text, explanations, or markdown formatting outside of the final JSON object.
    """

    user_content = "\n".join(phrases_list)

    # llm.complete raises llm.LLMError (a RuntimeError) with a user-facing message.
    text = llm.complete(system_prompt, user_content, json_mode=True, reasoning_effort="low")
    try:
        return llm.parse_json(text)["vocabulary"]
    except (ValueError, KeyError, TypeError) as e:
        raise llm.LLMError(
            "The model's reply wasn't the expected vocabulary JSON. Try again, or try another OPENAI_MODEL.",
            "unknown", f"{e}: {text[:300]}",
        ) from e
