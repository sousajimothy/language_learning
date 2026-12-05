"""German: the app's first language.  Everything here was moved out of
``drills.py``, ``grade.py``, ``chat_import.py``, ``tts.py`` and the phone app
(issue #101) without changing what German learners see."""

from __future__ import annotations

import re

from german_pipeline.languages import AccentPolicy, Profile, collapse_lower

_TRANSLIT = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}


def _strip_umlauts(s: str) -> str:
    """Key that ignores umlaut dots (``schön`` = ``schon`` = ``schoen``);
    ``ß`` counts as ``ss``."""
    s = s.translate(str.maketrans(_TRANSLIT))
    for a, b in (("ae", "a"), ("oe", "o"), ("ue", "u")):
        s = s.replace(a, b)
    return s


PROFILE = Profile(
    code="de",
    name="German",
    native_name="Deutsch",
    label="DE",
    article_prefixes=("der", "die", "das"),
    genders={"der": "masculine", "die": "feminine", "das": "neuter"},
    article_choices=("der", "die", "das"),
    indefinite_articles=("ein", "eine"),
    term_prefix_re=r"(?:der|die|das|den|dem|des|ein|eine|einen|einem|einer|eines|sich)\s+",
    noun_notes_re=re.compile(r"\bSubstantiv\b", re.IGNORECASE),
    noun_sql=("notes LIKE '%Substantiv%' "
              "OR TRIM(de_mit_artikel) LIKE 'der %' "
              "OR TRIM(de_mit_artikel) LIKE 'die %' "
              "OR TRIM(de_mit_artikel) LIKE 'das %'"),
    normalize=collapse_lower,
    accent=AccentPolicy(
        chars="äöüß",
        translit=_TRANSLIT,
        strip=_strip_umlauts,
        tag="umlaut",
        accepted_note="Accepted. With umlauts/ß it's written: {expected}",
        mistake_note="Watch the umlauts and ß: {expected}",
    ),
    accent_keys=("ä", "ö", "ü", "ß"),
    greetings=("Guten Morgen", "Guten Tag", "Guten Abend"),
    ui={
        "translate_prompt": "Translate to German: {en}",
        "mcq_prompt": "Which German matches: {en}?",
        "article_prompt": "Article? ___ {noun}",
        "mcq_article_prompt": "Choose the correct article: ___ {noun}",
        "app_type_placeholder": "Type the German…",
        "app_reader_subtitle": "Paste a German text · tap words to save them",
        "app_tutor_subtitle": "Chat in German with your due and weak words",
        "app_correct": "Richtig!",
        "app_correct_slip": "Richtig, nearly perfect",
    },
    tts_voice="marin",
    # In German: a lone word such as "bekommen" otherwise often comes out as
    # English ("be common").  Tested on 14 such words: German instructions
    # were heard as German 12/14 times vs 8/14 with English instructions.
    tts_instructions={
        "word": (
            "Du bist eine deutsche Muttersprachlerin und liest ein einzelnes deutsches Wort aus dem "
            "Wörterbuch vor. Sprich es mit hochdeutscher Aussprache, deutlich und etwas langsam. "
            "Das Wort ist Deutsch, niemals Englisch."
        ),
        "sentence": (
            "Du bist eine deutsche Muttersprachlerin und liest einen Beispielsatz für Deutschlernende vor. "
            "Sprich hochdeutsch, natürlich und in ruhigem, etwas langsamem Tempo. "
            "Der Satz ist Deutsch, niemals Englisch."
        ),
    },
    prompt={
        "language": "German",
        "levels": "CEFR levels A1 to C1",
        "key_word": "deutsch",
        "key_word_article": "deutsch_mit_artikel",
    },
    tutor_topics=("Alltag", "Arbeit", "Wochenende", "Essen & Trinken", "Reisen", "Familie & Freunde"),
)
