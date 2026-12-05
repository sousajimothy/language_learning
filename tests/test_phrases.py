"""Tests for phrase matching in any form (issue #92): which words of a phrase
are required, stems, verbs from their forms, alternatives, and real phrases
from the vocabulary with sentences that use them (or don't).  Pure, no DB."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import phrases

# phrase, sentences that use it, sentences that don't
CASES = [
    ("Den Rhythmus beibehalten",
     ["Es ist wichtig, den Rhythmus beizubehalten.", "Ich behalte den Rhythmus bei.",
      "Wir haben den Rhythmus beibehalten.", "den Rhythmus beibehalten", "Behielt er den Rhythmus bei?",
      "dass sie ihren rhythmus beibehält"],
     ["Ich behalte das Buch.", "Rhythmus", "Der Rhythmus ist gut. Ich behalte das Buch."]),
    ("sich auf etwas freuen",
     ["Ich freue mich auf das Wochenende.", "Ich freue mich darauf.", "Sie hat sich aufs Essen gefreut."],
     ["Ich freue mich.", "Ich warte auf dich."]),
    ("jdm. etwas vorwerfen",
     ["Sie wirft ihm vor, dass er zu spät kommt.", "Er hat mir Faulheit vorgeworfen.",
      "Man kann ihr nichts vorwerfen."],
     ["Ich werfe den Ball."]),
    ("Bescheid sagen",
     ["Ich sage dir morgen Bescheid.", "Kannst du mir Bescheid sagen?", "Sie hat Bescheid gesagt."],
     ["Ich sage nichts."]),
    ("auf jeden Fall", ["Das mache ich auf jeden Fall!", "auf jeden fall"],
     ["Der Fall ist klar.", "Auf keinen Fall!"]),
    ("Glücksspiele spielen", ["Er spielt gern Glücksspiele.", "Ich habe nie ein Glücksspiel gespielt."],
     ["Glücksspiele sind gefährlich."]),
    ("inneren Frieden finden", ["Ich habe meinen inneren Frieden gefunden.", "Sie findet inneren Frieden."],
     ["Ich finde den Schlüssel."]),
    ("Asyl beantragt", ["Er will Asyl beantragen.", "Sie beantragt Asyl.", "Wir haben Asyl beantragt."],
     ["Asyl ist ein Recht."]),
    ("Verständnis haben für", ["Ich habe Verständnis für dich.", "Dafür hat sie viel Verständnis."],
     ["Verständnis ist wichtig.", "Ich habe Hunger."]),
    ("es eilig haben", ["Ich habe es eilig.", "Sie hatten es sehr eilig."], ["Eilig lief er weg."]),
    ("aufgewertet/ abgewertet werden", ["Die Währung wurde abgewertet.", "Das Viertel wird aufgewertet."],
     ["Die Währung ist stabil."]),
    ("Binnen/innerhalb von", ["Innerhalb von zwei Wochen."], ["Innerhalb der Stadt."]),
    ("keine Ausrede", ["Das ist keine Ausrede!", "Ich habe keine Ausreden."], ["Das ist eine Ausrede."]),
    ("Nicht übel", ["Das ist nicht übel."], ["Mir ist übel."]),
    ("fürs Erste", ["Fürs Erste reicht das.", "für das Erste"], ["Das Erste ist gut."]),
    ("vom Stephansdom", ["Ich komme vom Stephansdom.", "von dem Stephansdom"], ["Der Stephansdom ist groß."]),
    ("Trotz und wegen", ["Trotz des Regens und wegen der Kälte blieb ich."], ["Wegen des Regens blieb ich."]),
    ("er wurde überfallen", ["Gestern wurde ich überfallen.", "Sie haben die Bank überfallen."],
     ["Er fiel hin."]),
    ("Es musste schiefgehen", ["Es ging alles schief.", "Das muss schiefgehen."], ["Es ging gut."]),
    ("Flache Hierarchien", ["Wir haben flache Hierarchien.", "eine flache Hierarchie"],
     ["Die Hierarchie ist steil."]),
    ("ein niedriges Regal", ["Ich kaufe ein niedrigeres Regal.", "in dem niedrigen Regal"],
     ["Das Regal ist hoch."]),
    ("Rar gesät", ["Gute Leute sind rar gesät."], ["Ich habe gesät."]),
    ("erstellt Modelle", ["Ich erstelle ein Modell.", "Sie hat viele Modelle erstellt."],
     ["Das Modell ist schön."]),
    ("sie sind aufdringlich", ["Er ist so aufdringlich."], ["Aufdringlich!"]),
    ("Die Mischung macht's", ["Die Mischung macht es.", "Die Mischung macht's!"], ["Die Mischung ist gut."]),
    ("Los, beeil dich", ["Beeil dich, los!", "Los, beeilt euch!"], ["Los geht's!"]),
    ("Sie ahnen nicht", ["Du ahnst nicht, wie schön das ist."], ["Ich ahne es."]),
    ("zur Viktorianischen Ära", ["Zur viktorianischen Ära gab es das.", "zu der viktorianischen Ära"],
     ["Die viktorianische Ära."]),
    ("Alle drei", ["Alle drei kommen."], ["Drei kommen."]),
    ("in Würfel schneiden", ["Ich schneide die Kartoffeln in Würfel.", "in Würfel geschnitten"],
     ["Ich schneide Brot."]),
    ("die Fenster zerbrechen", ["Das Fenster zerbrach.", "Er hat das Fenster zerbrochen."],
     ["Das Fenster ist offen."]),
    ("bei 220 Grad", ["Backen bei 200 Grad."], ["Es ist 20 Grad."]),
    ("Gute Reise!", ["Ich wünsche dir eine gute Reise."], ["Die Reise war lang."]),
    ("Jemandem etwas zutrauen", ["Ich traue dir das zu.", "Das hätte ich ihm nicht zugetraut."],
     ["Ich traue mich nicht."]),
    ("viele kulturelle Unterschiede", ["Es gibt viele kulturelle Unterschiede."],
     ["Es gibt kulturelle Unterschiede."]),
    ("Frei nehmen", ["Ich nehme mir morgen frei."], ["Ich nehme das Buch."]),
    ("Lust haben auf", ["Ich habe Lust auf Pizza.", "Ich habe keine Lust darauf."], ["Ich habe Pizza."]),
    ("sich Mühe geben", ["Sie gibt sich viel Mühe."], ["Sie gibt mir das Buch."]),
    ("in Ruhe lassen", ["Lass mich in Ruhe!"], ["Ich brauche Ruhe."]),
    ("eine Entscheidung treffen", ["Wir trafen eine schwere Entscheidung."], ["Wir treffen uns morgen."]),
    ("jemanden kennenlernen", ["Ich lerne ihn morgen kennen.", "Wir haben uns gestern kennengelernt."],
     ["Ich lerne Deutsch."]),
    ("spazieren gehen", ["Wir gehen im Park spazieren."], ["Wir gehen nach Hause."]),
]


@pytest.mark.parametrize("phrase,text", [(p, t) for p, yes, _no in CASES for t in yes])
def test_phrase_used_in_other_forms(phrase, text):
    assert phrases.phrase_used(phrase, text) is True


@pytest.mark.parametrize("phrase,text", [(p, t) for p, _yes, no in CASES for t in no])
def test_phrase_not_used(phrase, text):
    assert phrases.phrase_used(phrase, text) is False


def _required(phrase):
    return [[(w.text, w.kind) for w in alt] for alt in phrases.compile_phrase(phrase)]


def test_compile_drops_articles_pronouns_and_placeholders():
    assert _required("Den Rhythmus beibehalten") == [[("rhythmus", "open"), ("beibehalten", "open")]]
    assert _required("jdm. etwas vorwerfen") == [[("vorwerfen", "open")]]
    assert _required("sich auf etwas freuen") == [[("auf", "prep"), ("freuen", "open")]]
    assert _required("auf jeden Fall") == [[("auf", "prep"), ("jeden", "family"), ("fall", "open")]]


def test_compile_auxiliary_only_when_it_is_the_verb():
    assert _required("er wurde überfallen") == [[("überfallen", "open")]]
    assert _required("Verständnis haben für") == [
        [("verständnis", "open"), ("haben", "aux"), ("für", "prep")]]


def test_compile_alternatives():
    assert _required("aufgewertet/ abgewertet werden") == [[("aufgewertet", "open")], [("abgewertet", "open")]]
    assert _required("Binnen/innerhalb von") == [[("binnen", "prep"), ("von", "prep")],
                                                [("innerhalb", "prep"), ("von", "prep")]]
    assert _required("die Gemeinde/die Kommune") == [[("gemeinde", "open")], [("kommune", "open")]]
    assert _required("sich (etwas) leisten können = afford") == [[("leisten", "open"), ("können", "aux")]]


def test_compile_leaves_single_words_and_function_words_to_the_caller():
    assert phrases.compile_phrase("Termin") == ()
    assert phrases.compile_phrase("geklaut/ gestohlen") == ()
    assert phrases.compile_phrase("das habe ich") == ()
    assert phrases.phrase_used("das habe ich", "das habe ich") is None
    assert phrases.compile_phrase("kennenlernen")          # a particle verb the Reader doesn't split


def test_stems_ignore_umlauts_endings_and_comparison():
    assert phrases.stems("Häuser") & phrases.stems("Haus")
    assert phrases.stems("Vögel") & phrases.stems("Vogel")
    assert phrases.stems("Glücksspiele") & phrases.stems("Glücksspiel")
    assert phrases.stems("niedrigeres") & phrases.stems("niedrig")
    assert not phrases.stems("Hund") & phrases.stems("Hand")


def test_verb_lemmas_from_forms():
    assert "beantragen" in phrases.verb_lemmas("beantragt")
    assert "säen" in phrases.verb_lemmas("gesät")
    assert "überfallen" in phrases.verb_lemmas("überfallen")
    assert "erstellen" in phrases.verb_lemmas("erstellt")
    assert phrases.verb_lemmas("und") == frozenset()


def test_particle_verb():
    assert phrases.particle_verb("schiefgehen") == ("schief", "gehen")
    assert phrases.particle_verb("kennenlernen") == ("kennen", "lernen")
    assert phrases.particle_verb("verlassen") is None
    assert phrases.particle_verb("aufstehen") is None
