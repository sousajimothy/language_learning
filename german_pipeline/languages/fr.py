"""French (epic #95): A1 to B2.

Articles: ``le`` (masculine), ``la`` (feminine), ``l'`` (either, before a
vowel sound), ``les`` (plural); ``un`` / ``une`` / ``des``.  ``le`` and ``la``
elide to ``l'`` before a vowel or a mute *h* ("l'école", "l'homme"), but not
before an *h aspiré* ("le héros", "la honte").  Only a noun whose dictionary
form shows ``le`` or ``la`` gets an article drill: ``l'`` and ``les`` don't
show the gender (the gender drill, #109, will use the notes for those).

Accents (grading, #108 may refine it): a missing or wrong accent is a
mistake flagged ``accent``, like a missing umlaut in German; ``oe`` / ``ae``
for ``œ`` / ``æ`` is accepted.
"""

from __future__ import annotations

import re

from german_pipeline.languages import AccentPolicy, Profile, collapse_lower, strip_marks

_APOSTROPHE_RE = re.compile(r"\s*['’ʼ]\s*")
_LIGATURES = {"œ": "oe", "æ": "ae"}


def normalize(s: str) -> str:
    """Lower-case, collapse spaces, one kind of apostrophe without spaces
    around it ("L’ école" → "l'école")."""
    return _APOSTROPHE_RE.sub("'", collapse_lower(s))


def _strip_accents(s: str) -> str:
    """Key that ignores accents and ligatures (``élève`` = ``eleve``)."""
    return strip_marks(s.translate(str.maketrans(_LIGATURES)))


#: Common words with an *h aspiré* (no elision, no liaison).  Lower-case,
#: without accents (compared with ``strip_marks``).
H_ASPIRE = frozenset("""
    hache haie haine hall halle halte hamac hameau hamburger hamster hanche handball handicap
    hangar hanter harceler hardi hareng haricot harpe hasard hate haut hauteur haute heros
    herisson hernie hetre hibou hierarchie hippie hobby hockey hollande homard honte hors
    hotte houx hublot huit huitieme hurler hutte
""".split())


PROFILE = Profile(
    code="fr",
    name="French",
    native_name="Français",
    label="FR",
    article_prefixes=("l'", "les", "le", "la"),
    genders={"le": "masculine", "la": "feminine", "les": "plural",
             "un": "masculine", "une": "feminine"},
    article_choices=("le", "la"),
    indefinite_articles=("un", "une", "des"),
    # Applied after Chat Import turned apostrophes into spaces ("l'école" → "l école").
    term_prefix_re=r"(?:de la|les|le|la|une|un|des|du|de|se|qu|l|d|s)\s+",
    noun_notes_re=re.compile(r"\b(?:nom|noun)\b", re.IGNORECASE),
    noun_sql=("LOWER(notes) LIKE 'nom%' OR LOWER(notes) LIKE '%noun%' "
              "OR TRIM(de_mit_artikel) LIKE 'le %' "
              "OR TRIM(de_mit_artikel) LIKE 'la %'"),
    normalize=normalize,
    accent=AccentPolicy(
        chars="àâäçéèêëîïôöùûüÿœæ",
        translit=_LIGATURES,
        strip=_strip_accents,
        tag="accent",
        accepted_note="Accepted. Written with the ligature: {expected}",
        mistake_note="Watch the accents: {expected}",
    ),
    accent_keys=("é", "è", "ê", "à", "â", "ç", "ô", "û", "ù", "ë", "ï", "î", "œ"),
    greetings=("Bonjour", "Bonjour", "Bonsoir"),
    ui={
        "translate_prompt": "Translate to French: {en}",
        "mcq_prompt": "Which French matches: {en}?",
        "article_prompt": "Article? ___ {noun}",
        "mcq_article_prompt": "Choose the correct article: ___ {noun}",
        "app_type_placeholder": "Type the French…",
        "app_reader_subtitle": "Paste a French text · tap words to save them",
        "app_tutor_subtitle": "Chat in French with your due and weak words",
        "app_correct": "Exact\u00a0!",
        "app_correct_slip": "Exact, nearly perfect",
    },
    tts_voice="marin",
    # In French, for the same reason as German: a lone word read with
    # English instructions may come out English (pronunciation comes with #105).
    tts_instructions={
        "word": (
            "Tu es une locutrice native du français et tu lis un seul mot français tiré du "
            "dictionnaire. Prononce-le avec une prononciation française standard, clairement et "
            "un peu lentement. Le mot est en français, jamais en anglais."
        ),
        "sentence": (
            "Tu es une locutrice native du français et tu lis une phrase d'exemple pour des "
            "personnes qui apprennent le français. Parle un français standard, naturel, à un "
            "rythme calme et un peu lent. La phrase est en français, jamais en anglais."
        ),
    },
    prompt={
        "language": "French",
        "levels": "CEFR levels A1 to B2",
        "key_word": "francais",
        "key_word_article": "francais_avec_article",
        # AI tutor (#119): what to correct, and an example of a kind note.
        "tutor_problems": ("grammar, gender and agreement, verb forms (tense, auxiliary être or avoir), "
                           "elision, word order, word choice, spelling and accents"),
        "tutor_note_example": "aller forms its passé composé with être.",
    },
    tutor_topics=("La vie quotidienne", "Le travail", "Le week-end", "Manger et boire", "Les voyages",
                  "La famille et les amis"),
    elides=("le", "la"),
    elided="l'",
    h_aspire=H_ASPIRE,
)
